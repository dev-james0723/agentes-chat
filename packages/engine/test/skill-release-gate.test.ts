import { afterEach, describe, expect, test } from "bun:test";
import { and, eq, schema } from "@agenteschat/db";
import {
  addRunStep,
  agentSkillByName,
  buildRunContext,
  convertSkillResearch,
  createAgent,
  decideProposal,
  enabledSkills,
  getSkill,
  getSkillSettings,
  insertMessage,
  listSkillResearch,
  NEW_AGENT_DEFAULTS,
  promoteSkill,
  releaseSkillResearch,
  researchForReview,
  reviewSkillResearch,
  saveSkill,
  setAgentSkillCanary,
  setAgentSkills,
  setSkillSettings,
  submitSkillResearch,
  type ToolContext,
  updateSkill,
} from "../src";
import { addMember, type Fixture, setup } from "./fixtures";

// ADR 0215: the skill release gate and research intake.

let f: Fixture;
afterEach(async () => {
  await f?.close();
});

const deps = () => ({ db: f.db, blobs: f.artifactDeps.blobs });
const md = (name: string, body: string) => ({
  name,
  description: `Use for ${name}.`,
  body,
  metadata: {},
  source: "manual" as const,
});
const row = async (id: string) => (await f.db.select().from(schema.skills).where(eq(schema.skills.id, id)))[0] ?? null;
const bySlug = async (slug: string) =>
  (
    await f.db
      .select()
      .from(schema.skills)
      .where(and(eq(schema.skills.orgId, f.org.id), eq(schema.skills.slug, slug)))
  )[0] ?? null;

async function canaryAgent() {
  const agent = await createAgent(f.db, f.owner.id, f.org.id, { name: "Canary", handle: "canary" }, NEW_AGENT_DEFAULTS);
  await setAgentSkillCanary(f.db, f.owner.id, f.org.id, agent.id, true);
  return agent;
}

async function reviewerAgent() {
  return createAgent(f.db, f.owner.id, f.org.id, { name: "Jacob", handle: "jacob" }, NEW_AGENT_DEFAULTS);
}

const gateOn = () => setSkillSettings(f.db, f.owner.id, f.org.id, { releaseGate: true });

describe("off, nothing changes", () => {
  test("a new skill is stable and goes on for any agent", async () => {
    f = await setup();
    expect((await getSkillSettings(f.db, f.owner.id, f.org.id)).releaseGate).toBe(false);
    const s = await saveSkill(deps(), f.owner.id, f.org.id, md("plain", "# plain"));
    expect(s.release).toBe("stable");
    await setAgentSkills(f.db, f.owner.id, f.org.id, f.agent.id, [{ skillId: s.id, enabled: true }]);
    expect((await enabledSkills(f.db, f.org.id, f.agent.id)).map((k) => k.name)).toContain("plain");
  });
});

describe("on", () => {
  test("a new skill is a candidate: refused for a production agent, served only to a canary", async () => {
    f = await setup();
    await gateOn();
    const s = await saveSkill(deps(), f.owner.id, f.org.id, md("fresh", "# fresh"));
    expect([s.release, s.candidateOf]).toEqual(["candidate", null]);
    await expect(
      setAgentSkills(f.db, f.owner.id, f.org.id, f.agent.id, [{ skillId: s.id, enabled: true }]),
    ).rejects.toThrow("candidate");
    // Even an assignment made another way (a direct row) doesn't serve it to a production agent.
    await f.db.insert(schema.agentSkills).values({ orgId: f.org.id, agentId: f.agent.id, skillId: s.id });
    expect((await enabledSkills(f.db, f.org.id, f.agent.id)).map((k) => k.name)).not.toContain("fresh");
    expect(await agentSkillByName(f.db, f.org.id, f.agent.id, "fresh")).toBeNull();
    const canary = await canaryAgent();
    await setAgentSkills(f.db, f.owner.id, f.org.id, canary.id, [{ skillId: s.id, enabled: true }]);
    expect((await agentSkillByName(f.db, f.org.id, canary.id, "fresh"))?.body).toBe("# fresh");
    // A canary switched off stops loading it at once.
    await setAgentSkillCanary(f.db, f.owner.id, f.org.id, canary.id, false);
    expect(await agentSkillByName(f.db, f.org.id, canary.id, "fresh")).toBeNull();
  });

  test("a new version of a stable skill (a save, an update from its link, an edit) lands in its candidate", async () => {
    f = await setup();
    const stable = await saveSkill(deps(), f.owner.id, f.org.id, md("deploy", "# v1"));
    await setAgentSkills(f.db, f.owner.id, f.org.id, f.agent.id, [{ skillId: stable.id, enabled: true }]);
    await gateOn();
    const cand = await saveSkill(deps(), f.owner.id, f.org.id, md("deploy", "# v2 from a save"));
    expect([cand.name, cand.release, cand.candidateOf]).toEqual(["deploy-candidate", "candidate", stable.id]);
    expect((await row(stable.id))?.body).toBe("# v1");
    expect((await agentSkillByName(f.db, f.org.id, f.agent.id, "deploy"))?.body).toBe("# v1");
    const edited = await updateSkill(deps(), f.owner.id, f.org.id, stable.id, { body: "# v2 from an edit" });
    expect([edited.name, edited.body]).toEqual(["deploy-candidate", "# v2 from an edit"]);
    expect((await row(stable.id))?.version).toBe(1);
    await expect(updateSkill(deps(), f.owner.id, f.org.id, cand.id, { defaultForNewAgents: true })).rejects.toThrow(
      "candidate",
    );
  });

  test("an agent's fix to a stable skill is a proposal; accepting it writes the candidate", async () => {
    f = await setup({ skillTools: true });
    const stable = await saveSkill(deps(), f.owner.id, f.org.id, md("deploy", "# deploy\n1. Build."));
    await setAgentSkills(f.db, f.owner.id, f.org.id, f.agent.id, [{ skillId: stable.id, enabled: true }]);
    await gateOn();
    const msg = await insertMessage(f.db, {
      orgId: f.org.id,
      channelId: f.general.id,
      author: { type: "person", userId: f.owner.id },
      body: "@dev deploy it",
    });
    const [run] = await f.db
      .insert(schema.agentRuns)
      .values({
        orgId: f.org.id,
        agentId: f.agent.id,
        channelId: f.general.id,
        threadRootId: msg.id,
        triggerMessageId: msg.id,
        trigger: "mention",
        hop: 1,
        status: "done",
      })
      .returning();
    if (!run) throw new Error("no run");
    const context = await buildRunContext(f.db, run, f.agent, { maxMessages: 100, toolsAvailable: true });
    await f.db
      .update(schema.agentRuns)
      .set({ transcript: { publicationCapture: context.publicationCapture } })
      .where(eq(schema.agentRuns.id, run.id));
    const toolUseId = `tu_${crypto.randomUUID()}`;
    await addRunStep(f.db, run, "tool_call", { toolUseId, name: "load_skill", input: { name: "deploy" } });
    await addRunStep(f.db, run, "tool_result", {
      toolUseId,
      name: "load_skill",
      content: "loaded",
      isError: false,
      data: { skill: { id: stable.id, version: stable.version } },
    });
    const ctx: ToolContext = {
      db: f.db,
      orgId: f.org.id,
      agentId: f.agent.id,
      runId: run.id,
      channelId: run.channelId,
      threadRootId: run.triggerMessageId,
      triggerMessageId: run.triggerMessageId,
    };
    const r = await f.tools?.invoke(ctx, {
      toolUseId: `tu_${crypto.randomUUID()}`,
      name: "update_skill",
      input: { name: "deploy", body: "# deploy\n1. Build.\n2. Test." },
    });
    if (r?.type !== "result") throw new Error(`expected a result, got ${r?.type}`);
    expect(r.output.content).toContain("stable");
    expect((await row(stable.id))?.body).toBe("# deploy\n1. Build.");
    const [p] = await f.db.select().from(schema.contextProposals).where(eq(schema.contextProposals.orgId, f.org.id));
    expect(p?.status).toBe("pending");
    await decideProposal(f.db, f.owner.id, f.org.id, p?.id ?? "", "accept", { blobs: f.artifactDeps.blobs });
    expect((await row(stable.id))?.body).toBe("# deploy\n1. Build.");
    const cand = await bySlug("deploy-candidate");
    expect([cand?.release, cand?.body, cand?.releaseRecord?.candidateOf]).toEqual([
      "candidate",
      "# deploy\n1. Build.\n2. Test.",
      stable.id,
    ]);
  });
});

describe("promotion", () => {
  const evidence = (reviewer: { agentId?: string; userId?: string }, canaryId: string) => ({
    reviewer: { ...reviewer, verdict: "Accurate; no unsafe steps; sources check out." },
    ci: "bun run ci:local PASS 21/21, receipt ci-local.log",
    canary: { agentId: canaryId, result: "5/5 tasks passed" },
  });

  test("needs independent review, local CI and a canary run; a candidate of a stable skill becomes its next version", async () => {
    f = await setup();
    const author = await addMember(f.db, f.org.id, "admin", "author");
    const stable = await saveSkill(deps(), author.id, f.org.id, md("deploy", "# v1"));
    await setAgentSkills(f.db, f.owner.id, f.org.id, f.agent.id, [{ skillId: stable.id, enabled: true }]);
    await gateOn();
    const cand = await saveSkill(deps(), author.id, f.org.id, md("deploy", "# v2"));
    const canary = await canaryAgent();
    const jacob = await reviewerAgent();
    await setAgentSkills(f.db, f.owner.id, f.org.id, canary.id, [{ skillId: cand.id, enabled: true }]);

    // Not on a canary, not independent, no evidence: refused, and nothing changes.
    await expect(
      promoteSkill(deps(), f.owner.id, f.org.id, cand.id, evidence({ agentId: jacob.id }, f.agent.id)),
    ).rejects.toThrow("canary");
    await expect(
      promoteSkill(deps(), f.owner.id, f.org.id, cand.id, evidence({ userId: author.id }, canary.id)),
    ).rejects.toThrow("other than");
    await expect(
      promoteSkill(deps(), f.owner.id, f.org.id, cand.id, { ...evidence({ agentId: jacob.id }, canary.id), ci: " " }),
    ).rejects.toThrow("CI");
    const member = await addMember(f.db, f.org.id, "member");
    await expect(
      promoteSkill(deps(), member.id, f.org.id, cand.id, evidence({ agentId: jacob.id }, canary.id)),
    ).rejects.toThrow();
    expect((await row(stable.id))?.body).toBe("# v1");

    const promoted = await promoteSkill(
      deps(),
      f.owner.id,
      f.org.id,
      cand.id,
      evidence({ agentId: jacob.id }, canary.id),
    );
    expect([promoted.id, promoted.name, promoted.version, promoted.body, promoted.release]).toEqual([
      stable.id,
      "deploy",
      2,
      "# v2",
      "stable",
    ]);
    expect(promoted.promoted?.byUserId).toBe(f.owner.id);
    expect((await agentSkillByName(f.db, f.org.id, f.agent.id, "deploy"))?.body).toBe("# v2");
    const archived = await row(cand.id);
    expect(archived?.deletedAt).not.toBeNull();
    const assignments = await f.db.select().from(schema.agentSkills).where(eq(schema.agentSkills.skillId, cand.id));
    expect(assignments.every((a) => !a.enabled)).toBe(true);
    const audit = await f.db
      .select()
      .from(schema.auditLog)
      .where(and(eq(schema.auditLog.orgId, f.org.id), eq(schema.auditLog.action, "skill.promoted")));
    expect(audit).toHaveLength(1);
    // A second promotion of the archived candidate is refused.
    await expect(
      promoteSkill(deps(), f.owner.id, f.org.id, cand.id, evidence({ agentId: jacob.id }, canary.id)),
    ).rejects.toThrow();
  });

  test("a new candidate becomes stable itself", async () => {
    f = await setup();
    await gateOn();
    const cand = await saveSkill(deps(), f.owner.id, f.org.id, md("brand-new", "# new"));
    const canary = await canaryAgent();
    const jacob = await reviewerAgent();
    const done = await promoteSkill(deps(), f.owner.id, f.org.id, cand.id, evidence({ agentId: jacob.id }, canary.id));
    expect([done.id, done.release]).toEqual([cand.id, "stable"]);
    await setAgentSkills(f.db, f.owner.id, f.org.id, f.agent.id, [{ skillId: cand.id, enabled: true }]);
    expect((await agentSkillByName(f.db, f.org.id, f.agent.id, "brand-new"))?.body).toBe("# new");
  });
});

describe("research intake", () => {
  const source = [{ url: "https://example.com/paper", title: "A paper", retrievedAt: "2026-12-02" }];

  test("private to its owner until released; reviewed by another agent; a person makes it a candidate", async () => {
    f = await setup();
    const otherAdmin = await addMember(f.db, f.org.id, "admin", "other-admin");
    const jacob = await reviewerAgent();
    const material = "---\nname: research-skill\ndescription: Use for research-skill.\n---\n# Steps\n1. Do it.";
    const r = await submitSkillResearch(
      f.db,
      { orgId: f.org.id, agentId: f.agent.id, runId: null, ownerUserId: f.owner.id },
      { title: "Better steps", material, sources: source },
    );
    expect(r.state).toBe("private");
    expect(await listSkillResearch(f.db, otherAdmin.id, f.org.id)).toHaveLength(0);
    expect(await researchForReview(f.db, f.org.id, jacob.id)).toHaveLength(0);
    await expect(
      reviewSkillResearch(f.db, { orgId: f.org.id, agentId: jacob.id }, r.id, { verdict: "recommend", notes: "ok" }),
    ).rejects.toThrow();
    await expect(releaseSkillResearch(f.db, otherAdmin.id, f.org.id, r.id)).rejects.toThrow();

    await releaseSkillResearch(f.db, f.owner.id, f.org.id, r.id);
    expect(await listSkillResearch(f.db, otherAdmin.id, f.org.id)).toHaveLength(1);
    // Its own agent can't review it; another can.
    expect(await researchForReview(f.db, f.org.id, f.agent.id)).toHaveLength(0);
    await expect(
      reviewSkillResearch(f.db, { orgId: f.org.id, agentId: f.agent.id }, r.id, { verdict: "recommend", notes: "x" }),
    ).rejects.toThrow("own");
    await expect(convertSkillResearch(deps(), f.owner.id, f.org.id, r.id, { skillMarkdown: material })).rejects.toThrow(
      "recommended",
    );
    await reviewSkillResearch(f.db, { orgId: f.org.id, agentId: jacob.id }, r.id, {
      verdict: "recommend",
      notes: "Sources check out.",
    });

    // The gate is off here, and research still becomes a candidate.
    const { skill, research } = await convertSkillResearch(deps(), f.owner.id, f.org.id, r.id, {
      skillMarkdown: material,
    });
    expect([skill.name, skill.release, research.state]).toEqual(["research-skill", "candidate", "converted"]);
    await expect(
      setAgentSkills(f.db, f.owner.id, f.org.id, f.agent.id, [{ skillId: skill.id, enabled: true }]),
    ).rejects.toThrow("candidate");
    // The agent that did the research can't be its independent reviewer at promotion.
    const canary = await canaryAgent();
    await expect(
      promoteSkill(deps(), f.owner.id, f.org.id, skill.id, {
        reviewer: { agentId: f.agent.id, verdict: "fine" },
        ci: "PASS",
        canary: { agentId: canary.id, result: "PASS" },
      }),
    ).rejects.toThrow("other than");
  });

  test("sources are required https links; nothing is a skill until converted", async () => {
    f = await setup();
    const at = { orgId: f.org.id, agentId: f.agent.id, runId: null, ownerUserId: f.owner.id };
    await expect(submitSkillResearch(f.db, at, { title: "t", material: "m", sources: [] })).rejects.toThrow("link");
    await expect(
      submitSkillResearch(f.db, at, { title: "t", material: "m", sources: [{ url: "http://insecure.example" }] }),
    ).rejects.toThrow("https");
    const before = await f.db.select().from(schema.skills).where(eq(schema.skills.orgId, f.org.id));
    await submitSkillResearch(f.db, at, { title: "t", material: "m", sources: source });
    const after = await f.db.select().from(schema.skills).where(eq(schema.skills.orgId, f.org.id));
    expect(after.length).toBe(before.length);
  });
});

test("getSkill reports release fields", async () => {
  f = await setup();
  const s = await saveSkill(deps(), f.owner.id, f.org.id, md("fields", "# f"));
  const got = await getSkill(f.db, f.owner.id, f.org.id, s.id);
  expect([got.release, got.candidateOf, got.promoted]).toEqual(["stable", null, null]);
});
