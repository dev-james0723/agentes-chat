import { and, type Database, eq, or, type SQL, schema, sql } from "@agenteschat/db";
import { recordAudit } from "./audit";
import { NotFoundError, ValidationError } from "./errors";
import { requirePermission } from "./organizations";

/**
 * The skill release gate (ADR 0215), the part every skill path reads: whether it is on, a candidate's name, and which
 * agents a candidate serves. Promotion is in `skill-release.ts`.
 *
 * With the gate on, a new skill, and a new version of a stable one (a person's save, an update from its link, an
 * accepted proposal), land as a candidate: a skill with `release = 'candidate'` that only canary agents
 * (`agents.skill_canary`) load. A person who manages agents promotes it, with an independent review, a local CI run and
 * a canary run on record. Agents keep improving candidates by themselves; a stable skill changes only by promotion.
 */

export const CANDIDATE_SUFFIX = "-candidate";

/** The candidate a new version of stable skill `name` lands in: `<name>-candidate`, within a skill name's 64. */
export function candidateNameFor(name: string): string {
  const base = name.slice(0, 64 - CANDIDATE_SUFFIX.length).replace(/-+$/, "");
  return `${base}${CANDIDATE_SUFFIX}`;
}

/** Whether the workspace's release gate is on (off when it has no settings row). */
export async function releaseGateOn(db: Database, orgId: string): Promise<boolean> {
  const [row] = await db
    .select({ on: schema.organizationSettings.skillReleaseGate })
    .from(schema.organizationSettings)
    .where(eq(schema.organizationSettings.orgId, orgId));
  return row?.on ?? false;
}

/** Turns the release gate on or off (people who manage agents); audited. */
export async function setSkillReleaseGate(db: Database, actorId: string, orgId: string, on: boolean) {
  await requirePermission(db, actorId, orgId, "manage_agents");
  await db
    .insert(schema.organizationSettings)
    .values({ orgId, skillReleaseGate: on })
    .onConflictDoUpdate({
      target: schema.organizationSettings.orgId,
      set: { skillReleaseGate: on, updatedAt: new Date() },
    });
  await recordAudit(db, {
    orgId,
    actor: { type: "person", id: actorId },
    action: "skills.release_gate_changed",
    target: { type: "organization", id: orgId },
    details: { on },
  });
  return { releaseGate: on };
}

/** Makes an agent a canary for candidate skills, or not (people who manage agents); audited. */
export async function setAgentSkillCanary(db: Database, actorId: string, orgId: string, agentId: string, on: boolean) {
  await requirePermission(db, actorId, orgId, "manage_agents");
  const [row] = await db
    .update(schema.agents)
    .set({ skillCanary: on })
    .where(and(eq(schema.agents.id, agentId), eq(schema.agents.orgId, orgId)))
    .returning({ id: schema.agents.id });
  if (!row) throw new NotFoundError("Agent not found");
  await recordAudit(db, {
    orgId,
    actor: { type: "person", id: actorId },
    action: "agent.skill_canary_changed",
    target: { type: "agent", id: agentId },
    details: { on },
  });
  return { skillCanary: on };
}

export async function isSkillCanary(db: Database, orgId: string, agentId: string): Promise<boolean> {
  const [row] = await db
    .select({ on: schema.agents.skillCanary })
    .from(schema.agents)
    .where(and(eq(schema.agents.id, agentId), eq(schema.agents.orgId, orgId)));
  return row?.on ?? false;
}

/**
 * The condition a query serving skills to `agentId` adds: a stable skill, or a candidate when the agent is a canary.
 * Read in the same statement, so a canary switched off stops loading candidates at once.
 */
export function servedToAgent(agentId: string): SQL {
  return or(
    eq(schema.skills.release, "stable"),
    sql`exists (select 1 from ${schema.agents} where ${schema.agents.id} = ${agentId}::uuid and ${schema.agents.skillCanary})`,
  ) as SQL;
}

/** Refuses turning candidates on for an agent that isn't a canary, naming them. */
export async function assertCandidatesOnlyForCanary(
  db: Database,
  orgId: string,
  agentId: string,
  turnedOn: { id: string; name: string; release: string }[],
) {
  const candidates = turnedOn.filter((s) => s.release === "candidate");
  if (candidates.length === 0 || (await isSkillCanary(db, orgId, agentId))) return;
  throw new ValidationError(
    `${candidates.map((s) => s.name).join(", ")} ${candidates.length === 1 ? "is a candidate" : "are candidates"}: until a person promotes ${candidates.length === 1 ? "it" : "them"}, a candidate goes on only for canary agents.`,
    "skill.candidate_not_canary",
  );
}

/** The workspace's canary agents (people who manage agents). */
export async function listSkillCanaries(db: Database, actorId: string, orgId: string): Promise<string[]> {
  await requirePermission(db, actorId, orgId, "manage_agents");
  const rows = await db
    .select({ id: schema.agents.id })
    .from(schema.agents)
    .where(and(eq(schema.agents.orgId, orgId), eq(schema.agents.skillCanary, true)));
  return rows.map((r) => r.id);
}
