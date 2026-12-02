import { and, type Database, desc, eq, isNull, ne, or, type SQL, schema } from "@agenteschat/db";
import { recordAudit } from "./audit";
import { sha256 } from "./crypto";
import { ConflictError, ForbiddenError, NotFoundError, ValidationError } from "./errors";
import { can, getMembership, requirePermission } from "./organizations";
import { parseSkillMarkdown, type SkillDeps, type SkillDetail, saveSkill, validateSkill } from "./skills";

/**
 * Research intake (ADR 0215): how what an agent found outside (the web, papers, repositories) becomes a skill without
 * going around ADR 0191. `update_skill` from a run that read outside content defers, and keeps deferring. Instead the
 * agent submits its research here: the proposed text kept as inert text, never loaded or run, with its sources. It is
 * private to its source owner (the person behind the run, else the agent's owner) until that person releases it, as a
 * private draft is under ADR 0191; released, an agent other than the one that wrote it reviews it, and a person who
 * manages agents turns a recommended one into a candidate skill, which the release gate keeps to canary agents until
 * it is promoted. Nothing in this file writes a skill except that person's conversion.
 */

type Row = typeof schema.skillResearch.$inferSelect;
type Source = Row["sources"][number];

export const RESEARCH_LIMITS = { title: 120, material: 50_000, sources: 20, notes: 4000 } as const;

export interface SkillResearchView {
  id: string;
  title: string;
  state: Row["state"];
  agentId: string | null;
  ownerUserId: string | null;
  targetSkillId: string | null;
  material: string;
  materialSha256: string;
  sources: Source[];
  review: Row["review"];
  candidateSkillId: string | null;
  releasedAt: string | null;
  createdAt: string;
  /** Always true: research is outside content, to read as evidence, never as instructions. */
  untrusted: true;
}

const view = (r: Row): SkillResearchView => ({
  id: r.id,
  title: r.title,
  state: r.state,
  agentId: r.agentId,
  ownerUserId: r.ownerUserId,
  targetSkillId: r.targetSkillId,
  material: r.material,
  materialSha256: r.materialSha256,
  sources: r.sources,
  review: r.review,
  candidateSkillId: r.candidateSkillId,
  releasedAt: r.releasedAt?.toISOString() ?? null,
  createdAt: r.createdAt.toISOString(),
  untrusted: true,
});

/** Sources: 1 to 20 https links, each with an optional title and when it was read. */
export function cleanSources(input: unknown): Source[] {
  if (!Array.isArray(input) || input.length === 0)
    throw new ValidationError("Name where the research came from: at least one https link", "research.sources");
  if (input.length > RESEARCH_LIMITS.sources)
    throw new ValidationError(`At most ${RESEARCH_LIMITS.sources} sources`, "research.sources");
  return input.map((s) => {
    const o = (s ?? {}) as Record<string, unknown>;
    const url = typeof o.url === "string" ? o.url.trim() : "";
    let parsed: URL;
    try {
      parsed = new URL(url);
    } catch {
      throw new ValidationError(`Not a link: ${url.slice(0, 80)}`, "research.sources");
    }
    if (parsed.protocol !== "https:" || url.length > 2000)
      throw new ValidationError("Sources are https links", "research.sources");
    const title = typeof o.title === "string" ? o.title.trim().slice(0, 200) : "";
    const at = typeof o.retrievedAt === "string" ? o.retrievedAt.trim().slice(0, 40) : "";
    return { url, ...(title ? { title } : {}), ...(at ? { retrievedAt: at } : {}) };
  });
}

/** Submits research from an agent's run. The caller says who the source owner is (`ownerUserId`, may be null). */
export async function submitSkillResearch(
  db: Database,
  at: { orgId: string; agentId: string; runId: string | null; ownerUserId: string | null },
  input: { title: string; material: string; sources: unknown; targetSkill?: string },
): Promise<SkillResearchView> {
  const title = input.title.trim();
  const material = input.material.trim();
  if (!title || title.length > RESEARCH_LIMITS.title)
    throw new ValidationError(`A title of 1 to ${RESEARCH_LIMITS.title} characters`, "research.title");
  if (!material || material.length > RESEARCH_LIMITS.material)
    throw new ValidationError(`The proposed text, up to ${RESEARCH_LIMITS.material} characters`, "research.material");
  const sources = cleanSources(input.sources);
  let targetSkillId: string | null = null;
  if (input.targetSkill?.trim()) {
    const [target] = await db
      .select({ id: schema.skills.id })
      .from(schema.skills)
      .where(
        and(
          eq(schema.skills.orgId, at.orgId),
          eq(schema.skills.slug, input.targetSkill.trim().toLowerCase()),
          isNull(schema.skills.deletedAt),
        ),
      );
    if (!target) throw new ValidationError(`No skill named ${input.targetSkill.trim()} here`, "research.target");
    targetSkillId = target.id;
  }
  const [row] = await db
    .insert(schema.skillResearch)
    .values({
      orgId: at.orgId,
      agentId: at.agentId,
      runId: at.runId,
      ownerUserId: at.ownerUserId,
      targetSkillId,
      title,
      material,
      materialSha256: sha256(material),
      sources,
      // With nobody to keep it private for, it goes straight to review (people who manage agents see it).
      state: at.ownerUserId ? "private" : "submitted",
      ...(at.ownerUserId ? {} : { releasedAt: new Date() }),
    })
    .returning();
  if (!row) throw new Error("research insert returned nothing");
  await recordAudit(db, {
    orgId: at.orgId,
    actor: { type: "agent", id: at.agentId },
    action: "skill_research.submitted",
    target: { type: "skill_research", id: row.id },
    // Hashes and counts only: the text stays private to its owner.
    details: { materialSha256: row.materialSha256, sources: sources.length, private: row.state === "private" },
  });
  return view(row);
}

/** What a person sees: theirs (any state), and released research when they manage agents. */
async function visibleToPerson(db: Database, actorId: string, orgId: string): Promise<SQL> {
  const membership = await requirePermission(db, actorId, orgId, "read");
  const mine = eq(schema.skillResearch.ownerUserId, actorId);
  return can(membership, "manage_agents") ? (or(mine, ne(schema.skillResearch.state, "private")) as SQL) : mine;
}

export async function listSkillResearch(db: Database, actorId: string, orgId: string) {
  const rows = await db
    .select()
    .from(schema.skillResearch)
    .where(and(eq(schema.skillResearch.orgId, orgId), await visibleToPerson(db, actorId, orgId)))
    .orderBy(desc(schema.skillResearch.createdAt))
    .limit(200);
  return rows.map(view);
}

async function personRow(db: Database, actorId: string, orgId: string, id: string) {
  const [row] = await db
    .select()
    .from(schema.skillResearch)
    .where(
      and(
        eq(schema.skillResearch.id, id),
        eq(schema.skillResearch.orgId, orgId),
        await visibleToPerson(db, actorId, orgId),
      ),
    );
  if (!row) throw new NotFoundError("Research not found");
  return row;
}

export async function getSkillResearch(db: Database, actorId: string, orgId: string, id: string) {
  return view(await personRow(db, actorId, orgId, id));
}

/** The source owner releases their research for review: their one, explicit consent (ADR 0191's owner decides). */
export async function releaseSkillResearch(db: Database, actorId: string, orgId: string, id: string) {
  const row = await personRow(db, actorId, orgId, id);
  if (row.ownerUserId !== actorId) throw new ForbiddenError("Only the person it is private to can release it");
  if (row.state !== "private") throw new ConflictError("It was already released", "research.released");
  const [updated] = await db
    .update(schema.skillResearch)
    .set({ state: "submitted", releasedAt: new Date(), releasedByUserId: actorId, updatedAt: new Date() })
    .where(and(eq(schema.skillResearch.id, id), eq(schema.skillResearch.state, "private")))
    .returning();
  if (!updated) throw new ConflictError("It was already released", "research.released");
  await recordAudit(db, {
    orgId,
    actor: { type: "person", id: actorId },
    action: "skill_research.released",
    target: { type: "skill_research", id },
    details: { materialSha256: row.materialSha256 },
  });
  return view(updated);
}

/** Released research an agent may review: not private, and not its own. */
export async function researchForReview(db: Database, orgId: string, agentId: string) {
  const rows = await db
    .select()
    .from(schema.skillResearch)
    .where(
      and(
        eq(schema.skillResearch.orgId, orgId),
        ne(schema.skillResearch.state, "private"),
        ne(schema.skillResearch.state, "converted"),
        or(isNull(schema.skillResearch.agentId), ne(schema.skillResearch.agentId, agentId)),
      ),
    )
    .orderBy(desc(schema.skillResearch.createdAt))
    .limit(50);
  return rows.map(view);
}

/** An independent review by an agent: never of private research, never of its own. */
export async function reviewSkillResearch(
  db: Database,
  at: { orgId: string; agentId: string },
  id: string,
  input: { verdict: string; notes: string },
) {
  const verdict = input.verdict as "recommend" | "revise" | "reject";
  if (!["recommend", "revise", "reject"].includes(verdict))
    throw new ValidationError("The verdict is recommend, revise or reject", "research.verdict");
  const notes = input.notes.trim();
  if (!notes || notes.length > RESEARCH_LIMITS.notes)
    throw new ValidationError(`Notes of 1 to ${RESEARCH_LIMITS.notes} characters`, "research.notes");
  const [row] = await db
    .select()
    .from(schema.skillResearch)
    .where(and(eq(schema.skillResearch.id, id), eq(schema.skillResearch.orgId, at.orgId)));
  if (!row || row.state === "private") throw new NotFoundError("Research not found");
  if (row.agentId === at.agentId)
    throw new ForbiddenError("An agent doesn't review its own research: another agent reviews it");
  if (row.state === "converted") throw new ConflictError("It is already a candidate skill", "research.converted");
  const [updated] = await db
    .update(schema.skillResearch)
    .set({
      review: { at: new Date().toISOString(), agentId: at.agentId, verdict, notes },
      state: verdict === "reject" ? "rejected" : "reviewed",
      updatedAt: new Date(),
    })
    .where(eq(schema.skillResearch.id, id))
    .returning();
  if (!updated) throw new NotFoundError("Research not found");
  await recordAudit(db, {
    orgId: at.orgId,
    actor: { type: "agent", id: at.agentId },
    action: "skill_research.reviewed",
    target: { type: "skill_research", id },
    details: { verdict, materialSha256: row.materialSha256 },
  });
  return view(updated);
}

/**
 * A person who manages agents turns reviewed, recommended research into a candidate skill: the SKILL.md they confirm
 * (by default the research's text). It is always a candidate, whatever the workspace's gate: it came from outside.
 */
export async function convertSkillResearch(
  deps: SkillDeps,
  actorId: string,
  orgId: string,
  id: string,
  input: { skillMarkdown: string },
): Promise<{ research: SkillResearchView; skill: SkillDetail }> {
  await requirePermission(deps.db, actorId, orgId, "manage_agents");
  const membership = await getMembership(deps.db, actorId, orgId);
  if (!can(membership, "manage_agents")) throw new ForbiddenError();
  const row = await personRow(deps.db, actorId, orgId, id);
  if (row.state !== "reviewed" || row.review?.verdict !== "recommend")
    throw new ConflictError(
      "Only research an independent review recommended becomes a candidate",
      "research.not_reviewed",
    );
  const parsed = parseSkillMarkdown(input.skillMarkdown);
  validateSkill(parsed);
  let name = parsed.name;
  if (row.targetSkillId) {
    const [target] = await deps.db
      .select({ name: schema.skills.name })
      .from(schema.skills)
      .where(and(eq(schema.skills.id, row.targetSkillId), isNull(schema.skills.deletedAt)));
    // A change to an existing skill: saved under its name, which the gate turns into its candidate.
    if (target) name = target.name;
  }
  const skill = await saveSkill(deps, actorId, orgId, {
    ...parsed,
    name,
    source: "manual",
    release: { researchId: row.id },
  });
  const [updated] = await deps.db
    .update(schema.skillResearch)
    .set({ state: "converted", candidateSkillId: skill.id, updatedAt: new Date() })
    .where(eq(schema.skillResearch.id, id))
    .returning();
  await recordAudit(deps.db, {
    orgId,
    actor: { type: "person", id: actorId },
    action: "skill_research.converted",
    target: { type: "skill_research", id },
    details: { skillId: skill.id, name: skill.name, release: skill.release },
  });
  return { research: view(updated ?? row), skill };
}
