/**
 * Turning an agent's skills on or off sends only what changed.
 *
 * The agent pages used to send every skill in the library with its on/off state. The server upserts each entry it is
 * sent (an absent entry keeps its row, and no row means off), so the unchanged entries were redundant, and once the
 * library passed the server's per-request limit (500) no agent could be saved at all ("That's more than fits here").
 * Sending only the difference also stops a save from overwriting a change someone else made after the page loaded.
 */

export type SkillAssignment = { skillId: string; enabled: boolean };

/** At most this many entries go in one request: well under the server's limit. */
export const SKILL_ASSIGNMENT_BATCH = 200;

/** The entries to send to go from `before` (the skills on now) to `after` (the skills that should be on). */
export function skillAssignmentChanges(before: Iterable<string>, after: Iterable<string>): SkillAssignment[] {
  const was = new Set(before);
  const now = new Set(after);
  const changes: SkillAssignment[] = [];
  for (const skillId of was) if (!now.has(skillId)) changes.push({ skillId, enabled: false });
  for (const skillId of now) if (!was.has(skillId)) changes.push({ skillId, enabled: true });
  return changes.sort((a, b) => (a.skillId < b.skillId ? -1 : a.skillId > b.skillId ? 1 : 0));
}

/**
 * Sends the changes in batches the server accepts, one after another, and returns the last response (the server
 * answers each request with the agent's whole list). Nothing to change sends nothing and returns undefined. A failed
 * batch stops the save and throws, so the page reports it; the batches already sent stay applied.
 */
export async function saveSkillAssignments<T>(
  changes: SkillAssignment[],
  send: (batch: SkillAssignment[]) => Promise<T>,
  batchSize: number = SKILL_ASSIGNMENT_BATCH,
): Promise<T | undefined> {
  let last: T | undefined;
  for (let i = 0; i < changes.length; i += batchSize) last = await send(changes.slice(i, i + batchSize));
  return last;
}
