import { afterEach, expect, test } from "bun:test";
import { and, eq, schema } from "@agenteschat/db";
import { browser, createTestServer, seedOrg, signUp, type TestServer } from "./harness";

// Regression: an agent's Tools and access page sent the whole library, and past 500 skills every save failed with
// "That's more than fits here". The page now sends only what changed; the server still validates every entry.

let t: TestServer | undefined;
afterEach(async () => {
  await t?.close();
  t = undefined;
});

type Listed = { skills: { id: string; name: string; enabled: boolean }[] };

async function start(skillCount: number, allOn: boolean) {
  t = await createTestServer();
  const b = browser(t);
  await signUp(b, "owner@example.com");
  const { orgId, agentId } = await seedOrg(b);
  const rows = Array.from({ length: skillCount }, (_, i) => {
    const name = `fixture-skill-${String(i).padStart(4, "0")}`;
    return { orgId, slug: name, name, description: `Use for ${name}.`, body: `# ${name}`, source: "manual" };
  });
  const made = rows.length > 0 ? await t.db.insert(schema.skills).values(rows).returning({ id: schema.skills.id }) : [];
  if (allOn && made.length > 0)
    await t.db.insert(schema.agentSkills).values(made.map((s) => ({ orgId, agentId, skillId: s.id, enabled: true })));
  const path = `/api/app/organizations/${orgId}/agents/${agentId}/skills`;
  const list = async () => ((await (await b(path)).json()) as Listed).skills;
  const put = (skills: { skillId: string; enabled: boolean }[]) => b(path, { method: "PUT", json: { skills } });
  return { b, orgId, agentId, ids: made.map((s) => s.id), list, put };
}

test("a small agent: one change is saved and nothing else moves", async () => {
  const s = await start(3, false);
  const res = await s.put([{ skillId: s.ids[1] as string, enabled: true }]);
  expect(res.status).toBe(200);
  const on = (await s.list()).filter((k) => k.enabled).map((k) => k.id);
  expect(on).toEqual([s.ids[1] as string]);
});

test("a large catalog (514 skills, all on): turning two off is a two-entry request that saves", async () => {
  const s = await start(514, true);
  const off = [s.ids[7] as string, s.ids[300] as string];
  const res = await s.put(off.map((skillId) => ({ skillId, enabled: false })));
  expect(res.status).toBe(200);
  const listed = await s.list();
  expect(listed).toHaveLength(514);
  expect(
    listed
      .filter((k) => !k.enabled)
      .map((k) => k.id)
      .sort(),
  ).toEqual([...off].sort());
  // The audit records only what was sent, not the library.
  if (!t) throw new Error("no test server");
  const audit = await t.db
    .select({ details: schema.auditLog.details })
    .from(schema.auditLog)
    .where(and(eq(schema.auditLog.orgId, s.orgId), eq(schema.auditLog.action, "agent.skills_changed")));
  const last = audit.at(-1);
  expect((last?.details as { skills?: unknown[] } | undefined)?.skills).toHaveLength(2);
});

test("an older page that still sends the whole 514-skill library is accepted", async () => {
  const s = await start(514, false);
  const res = await s.put(s.ids.map((skillId, i) => ({ skillId, enabled: i % 2 === 0 })));
  expect(res.status).toBe(200);
  expect((await s.list()).filter((k) => k.enabled)).toHaveLength(257);
});

test("the server still validates: past its limit, and a skill of another workspace, are refused", async () => {
  const s = await start(1, false);
  const tooMany = Array.from({ length: 2001 }, () => ({ skillId: s.ids[0] as string, enabled: true }));
  expect((await s.put(tooMany)).status).toBe(400);
  const foreign = await s.put([{ skillId: crypto.randomUUID(), enabled: true }]);
  expect(foreign.status).toBe(400);
  expect((await s.list()).filter((k) => k.enabled)).toHaveLength(0);
});

test("the same skill twice in one request: the last entry wins", async () => {
  const s = await start(1, false);
  const id = s.ids[0] as string;
  const res = await s.put([
    { skillId: id, enabled: true },
    { skillId: id, enabled: false },
  ]);
  expect(res.status).toBe(200);
  expect((await s.list())[0]?.enabled).toBe(false);
});
