import { and, type Database, eq, isNull, schema } from "@agenteschat/db";
import { recordAudit } from "./audit";
import { ConflictError, NotFoundError, ValidationError } from "./errors";
import { requirePermission } from "./organizations";
import {
  loadSkill,
  pinBlobs,
  type SkillDeps,
  type SkillDetail,
  saveSkill,
  skillDetail,
  skillFolderFiles,
} from "./skills";

/**
 * Promoting a candidate skill to stable (ADR 0215). Only a person who manages agents, signed in, promotes, and only
 * with the evidence the release gate asks for on record: an independent review (an agent or a person other than the one
 * who made it), a local CI run, and a run on a canary agent. A candidate of a stable skill becomes that skill's next
 * version and is archived; a new candidate becomes stable itself.
 */
type SkillPromotion = NonNullable<NonNullable<(typeof schema.skills.$inferSelect)["releaseRecord"]>["promoted"]>;

export interface PromotionEvidence {
  reviewer: { agentId?: string; userId?: string; verdict: string };
  ci: string;
  canary: { agentId: string; result: string };
}

const clean = (s: unknown, max: number) => (typeof s === "string" ? s.trim().slice(0, max) : "");

export async function promoteSkill(
  deps: SkillDeps,
  actorId: string,
  orgId: string,
  id: string,
  evidence: PromotionEvidence,
): Promise<SkillDetail> {
  await requirePermission(deps.db, actorId, orgId, "manage_agents");
  const verdict = clean(evidence.reviewer?.verdict, 2000);
  const ci = clean(evidence.ci, 2000);
  const canaryResult = clean(evidence.canary?.result, 2000);
  if (!verdict) throw new ValidationError("Say what the independent review found", "skill.promotion_review");
  if (!ci) throw new ValidationError("Say where the local CI run is and what it found", "skill.promotion_ci");
  if (!canaryResult) throw new ValidationError("Say what the canary run found", "skill.promotion_canary");
  const reviewerAgentId = evidence.reviewer?.agentId || undefined;
  const reviewerUserId = evidence.reviewer?.userId || undefined;
  if (!reviewerAgentId === !reviewerUserId)
    throw new ValidationError("Name one independent reviewer: an agent or a person", "skill.promotion_review");

  // Files are copied inside the transaction: the storage resolver is read first (a single-connection database waits).
  const blobs = await pinBlobs(deps.blobs, orgId);
  return deps.db.transaction(async (tx) => {
    const db = tx as unknown as Database;
    const [candidate] = await db
      .select()
      .from(schema.skills)
      .where(and(eq(schema.skills.id, id), eq(schema.skills.orgId, orgId), isNull(schema.skills.deletedAt)))
      .for("update");
    if (!candidate) throw new NotFoundError("Skill not found");
    if (candidate.release !== "candidate")
      throw new ConflictError("Only a candidate is promoted", "skill.not_candidate");

    // Independent: not the person who made it, not the agent that owns or researched it, not the one promoting it.
    const research = candidate.releaseRecord?.researchId
      ? (
          await db
            .select({ agentId: schema.skillResearch.agentId })
            .from(schema.skillResearch)
            .where(
              and(
                eq(schema.skillResearch.id, candidate.releaseRecord.researchId),
                eq(schema.skillResearch.orgId, orgId),
              ),
            )
        )[0]
      : undefined;
    if (reviewerUserId && (reviewerUserId === candidate.createdByUserId || reviewerUserId === actorId))
      throw new ValidationError(
        "The reviewer must be someone other than who made the candidate and who promotes it",
        "skill.promotion_not_independent",
      );
    if (reviewerAgentId && (reviewerAgentId === candidate.ownerAgentId || reviewerAgentId === research?.agentId))
      throw new ValidationError(
        "The reviewer must be an agent other than the one that made the candidate",
        "skill.promotion_not_independent",
      );
    if (reviewerAgentId) {
      const [agent] = await db
        .select({ id: schema.agents.id })
        .from(schema.agents)
        .where(and(eq(schema.agents.id, reviewerAgentId), eq(schema.agents.orgId, orgId)));
      if (!agent) throw new ValidationError("The reviewer agent isn't in this workspace", "skill.promotion_review");
    }
    const [canary] = await db
      .select({ id: schema.agents.id, skillCanary: schema.agents.skillCanary })
      .from(schema.agents)
      .where(and(eq(schema.agents.id, evidence.canary.agentId), eq(schema.agents.orgId, orgId)));
    if (!canary?.skillCanary)
      throw new ValidationError("The canary run must be on a canary agent of this workspace", "skill.promotion_canary");

    const promoted: SkillPromotion = {
      at: new Date().toISOString(),
      byUserId: actorId,
      reviewer: { ...(reviewerAgentId ? { agentId: reviewerAgentId } : { userId: reviewerUserId }), verdict },
      ci,
      canary: { agentId: canary.id, result: canaryResult },
      candidateVersion: candidate.version,
    };

    const stableId = candidate.releaseRecord?.candidateOf;
    let result: SkillDetail;
    if (stableId) {
      const [stable] = await db
        .select()
        .from(schema.skills)
        .where(and(eq(schema.skills.id, stableId), eq(schema.skills.orgId, orgId), isNull(schema.skills.deletedAt)))
        .for("update");
      if (!stable) throw new ConflictError("The skill this candidate updates is gone", "skill.candidate_orphan");
      const written = await saveSkill({ db, blobs }, actorId, orgId, {
        name: stable.name,
        description: candidate.description,
        body: candidate.body,
        metadata: candidate.metadata,
        source: candidate.source === "url" ? "url" : "manual",
        sourceUrl: candidate.sourceUrl ?? stable.sourceUrl,
        sourceVia: candidate.source === "url" ? (candidate.sourceVia as "github_app" | "github" | null) : undefined,
        ...(candidate.sourceHash ? { sourceHash: candidate.sourceHash } : {}),
        files: await skillFolderFiles({ db, blobs }, candidate),
        release: { promotion: true },
      });
      promoted.stableVersion = written.version;
      await db
        .update(schema.skills)
        .set({ releaseRecord: { ...(stable.releaseRecord ?? {}), promoted } })
        .where(eq(schema.skills.id, stable.id));
      // The candidate is archived: its text is the stable skill's now, and it goes off for every agent.
      await db
        .update(schema.skills)
        .set({ deletedAt: new Date(), releaseRecord: { ...candidate.releaseRecord, promoted }, updatedAt: new Date() })
        .where(eq(schema.skills.id, candidate.id));
      await db.update(schema.agentSkills).set({ enabled: false }).where(eq(schema.agentSkills.skillId, candidate.id));
      result = await skillDetail(db, await loadSkill(db, orgId, stable.id));
    } else {
      await db
        .update(schema.skills)
        .set({ release: "stable", releaseRecord: { ...candidate.releaseRecord, promoted }, updatedAt: new Date() })
        .where(eq(schema.skills.id, candidate.id));
      result = await skillDetail(db, await loadSkill(db, orgId, candidate.id));
    }
    await recordAudit(db, {
      orgId,
      actor: { type: "person", id: actorId },
      action: "skill.promoted",
      target: { type: "skill", id: stableId ?? candidate.id },
      details: { name: result.name, version: result.version, candidateId: candidate.id, promoted },
    });
    return result;
  });
}
