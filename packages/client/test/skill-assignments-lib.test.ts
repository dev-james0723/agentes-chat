import { describe, expect, test } from "bun:test";
import { SKILL_ASSIGNMENT_BATCH, saveSkillAssignments, skillAssignmentChanges } from "../src/lib/skill-assignments";

const ids = (n: number, prefix = "s") => Array.from({ length: n }, (_, i) => `${prefix}${String(i).padStart(4, "0")}`);

describe("skillAssignmentChanges", () => {
  test("a small agent: only the skill that changed is sent", () => {
    expect(skillAssignmentChanges(["a", "b"], ["a", "c"])).toEqual([
      { skillId: "b", enabled: false },
      { skillId: "c", enabled: true },
    ]);
  });

  test("nothing changed sends nothing", () => {
    expect(skillAssignmentChanges(["a", "b"], ["b", "a"])).toEqual([]);
  });

  test("a large agent with 514 skills on: turning two off sends two entries, not the library", () => {
    const library = ids(514);
    const before = library.slice(0, 493);
    const after = before.filter((id) => id !== "s0007" && id !== "s0100");
    const changes = skillAssignmentChanges(before, after);
    expect(changes).toEqual([
      { skillId: "s0007", enabled: false },
      { skillId: "s0100", enabled: false },
    ]);
  });

  test("a new agent (nothing on yet) sends only the skills chosen", () => {
    expect(skillAssignmentChanges([], ["x", "y"])).toEqual([
      { skillId: "x", enabled: true },
      { skillId: "y", enabled: true },
    ]);
  });

  test("duplicates in the inputs are ignored", () => {
    expect(skillAssignmentChanges(["a", "a"], ["b", "b"])).toEqual([
      { skillId: "a", enabled: false },
      { skillId: "b", enabled: true },
    ]);
  });
});

describe("saveSkillAssignments", () => {
  test("no change makes no request", async () => {
    let calls = 0;
    const result = await saveSkillAssignments([], async () => {
      calls++;
      return "server";
    });
    expect(calls).toBe(0);
    expect(result).toBeUndefined();
  });

  test("a change list larger than one request is sent in batches the server accepts", async () => {
    const changes = ids(1100).map((skillId) => ({ skillId, enabled: true }));
    const sizes: number[] = [];
    const result = await saveSkillAssignments(changes, async (batch) => {
      sizes.push(batch.length);
      return `after-${sizes.length}`;
    });
    expect(sizes.every((n) => n <= SKILL_ASSIGNMENT_BATCH)).toBe(true);
    expect(sizes.reduce((a, b) => a + b, 0)).toBe(1100);
    expect(result).toBe(`after-${sizes.length}`);
  });

  test("the batch size stays under the server's limit", () => {
    expect(SKILL_ASSIGNMENT_BATCH).toBeLessThanOrEqual(500);
  });

  test("a failing batch stops the save and surfaces the error", async () => {
    const changes = ids(450).map((skillId) => ({ skillId, enabled: false }));
    let calls = 0;
    await expect(
      saveSkillAssignments(changes, async () => {
        calls++;
        if (calls === 2) throw new Error("boom");
        return "ok";
      }),
    ).rejects.toThrow("boom");
    expect(calls).toBe(2);
  });
});
