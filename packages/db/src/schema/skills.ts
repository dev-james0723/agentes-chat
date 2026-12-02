import { sql } from "drizzle-orm";
import { boolean, check, index, integer, jsonb, pgTable, text, timestamp, unique, uuid } from "drizzle-orm/pg-core";
import { agents } from "./agents";
import { users } from "./auth";
import { organizations } from "./tenancy";

/**
 * Skills in Markdown (Agent Skills `SKILL.md` format), per organization:
 * a name and description the agent sees, and a body it loads on demand
 * (`load_skill`). No code runs: scripts are kept as "ignored" until the
 * sandbox exists (ADR 0020).
 */
/** A skill's release (ADR 0215). */
export type SkillRelease = "stable" | "candidate";

/** Who promoted a candidate, on what evidence (ADR 0215). Free text is evidence references, never instructions. */
export interface SkillPromotion {
  at: string;
  /** The person who authorized it, signed in. */
  byUserId: string;
  /** The independent reviewer: an agent or a person other than the one who made the candidate. */
  reviewer: { agentId?: string; userId?: string; verdict: string };
  /** Where the local CI run is (a receipt path or commit) and what it said. */
  ci: string;
  /** The canary agent it ran on and what came of it. */
  canary: { agentId: string; result: string };
  /** The version of the candidate that was promoted, and of the stable skill it made. */
  candidateVersion: number;
  stableVersion?: number;
}

/** `skills.release_record` (ADR 0215). */
export interface SkillReleaseRecord {
  /** A candidate made from a new version of a stable skill: that skill. */
  candidateOf?: string;
  /** Where the candidate came from: a person's save, an update from its link, or research (`skill_research`). */
  from?: "person" | "link" | "research";
  researchId?: string;
  promoted?: SkillPromotion;
}

/** Where a piece of research came from (ADR 0215): a link the agent read, and when. Untrusted. */
export interface SkillResearchSource {
  url: string;
  title?: string;
  retrievedAt?: string;
}

/**
 * Research waiting to become a skill (ADR 0215): `private` (only its source owner sees it), `submitted` (released
 * for review), `reviewed`, `rejected`, or `converted` (a person made a candidate skill from it).
 */
export type SkillResearchState = "private" | "submitted" | "reviewed" | "rejected" | "converted";

export interface SkillResearchReview {
  at: string;
  agentId?: string;
  userId?: string;
  verdict: "recommend" | "revise" | "reject";
  notes: string;
}

/** A changed file that runs, as its link has it now (`before` null: new); texts null past what the page shows. */
export interface SkillPendingFile {
  path: string;
  before: string | null;
  after: string | null;
  large?: boolean;
}

/**
 * An update from its link waiting for a person (`skills.pendingUpdate`): what its link held (`hash`), its files that
 * run (`scripts`, with their text in `files`) and its text (`body`, `description`), to show what it would change.
 */
export interface SkillPendingUpdate {
  hash: string;
  scripts: string[];
  at: string;
  dismissed?: boolean;
  /** When a person kept the skill as it is (`dismissed`). */
  dismissedAt?: string;
  edited?: boolean;
  body?: string;
  description?: string;
  files?: SkillPendingFile[];
}

export const skills = pgTable(
  "skills",
  {
    id: uuid()
      .primaryKey()
      .$defaultFn(() => Bun.randomUUIDv7()),
    orgId: uuid()
      .notNull()
      .references(() => organizations.id, { onDelete: "cascade" }),
    /** The skill's `name` (kebab-case, ≤ 64), unique in the org. */
    slug: text().notNull(),
    name: text().notNull(),
    description: text().notNull(),
    body: text().notNull(),
    /** Other frontmatter fields, as given. */
    metadata: jsonb().$type<Record<string, unknown>>().notNull().default({}),
    /** `upload`, `url` or `manual`. */
    source: text().notNull(),
    sourceUrl: text(),
    /**
     * How a private repository was read (`github_app` or the `github` connection), which updating reads through
     * again. Null: read with no credentials.
     */
    sourceVia: text(),
    version: integer().notNull().default(1),
    /** Enabled for agents created later. */
    defaultForNewAgents: boolean().notNull().default(false),
    createdByUserId: text().references(() => users.id, { onDelete: "set null" }),
    /** `person` (installed or written by people) or `agent` (promoted from an agent's how-tos, ADR 0120). */
    origin: text().notNull().default("person"),
    /** An agent-made skill's agent: the only one that may change it with `update_skill`. */
    ownerAgentId: uuid().references(() => agents.id, { onDelete: "set null" }),
    /** A person froze it: agents can't change it and decay leaves it alone. */
    locked: boolean().notNull().default(false),
    /** "Agentes melhoram as skills sozinhos" for this skill; null: the workspace's setting. */
    agentsImprove: boolean(),
    /**
     * Its release (ADR 0215): `stable` serves every agent it is on; `candidate` serves only canary agents
     * (`agents.skill_canary`) until a person promotes it. With the workspace's release gate on, a new skill, and a new
     * version of a stable one, land as candidates.
     */
    release: text().$type<SkillRelease>().notNull().default("stable"),
    /** The release gate's record: the stable skill a candidate would update, and how it was promoted. */
    releaseRecord: jsonb().$type<SkillReleaseRecord>(),
    /** `load_skill` calls, for an agent-made skill's decay. */
    useCount: integer().notNull().default(0),
    lastUsedAt: timestamp({ withTimezone: true }),
    /** "Atualizar sozinha": read from its link every day, with the rights of `autoUpdateUserId` (who turned it on). */
    autoUpdate: boolean().notNull().default(false),
    autoUpdateUserId: text().references(() => users.id, { onDelete: "set null" }),
    /** What its link held when last read (`skillSourceHash`): the same again is no new version. */
    sourceHash: text(),
    /** When its link was last read to update it. */
    checkedAt: timestamp({ withTimezone: true }),
    /**
     * An update from its link that adds or changes what runs (scripts, other executables), waiting for a person who
     * manages skills: what it held (`hash`) and those files. `dismissed`: said no to; the same content isn't raised again.
     * `edited`: it waits (also) because it would replace what agents changed (`editedSinceSource`).
     */
    pendingUpdate: jsonb().$type<SkillPendingUpdate>(),
    /**
     * Changed by an agent (or an accepted proposal) since its link last wrote it: the next update from its link waits
     * for a person (`pendingUpdate.edited`), since it would replace that change. A save of the whole skill clears it.
     */
    editedSinceSource: boolean().notNull().default(false),
    /**
     * The text its link last wrote, kept when an agent (or an accepted proposal) first changes it after that: what the
     * agents changed is measured from it, and so is what its link changed next. Null once its link writes it again.
     */
    linkBase: jsonb().$type<{ body: string; description: string; at: string }>(),
    /** The last refusal of an update from its link (its code), so a failure is reported once, not every day. */
    updateError: text(),
    /**
     * The last update from its link, or an agent's last change to it (`agentId`), to undo it: the version before (its
     * text) and the version it made.
     */
    lastUpdate: jsonb().$type<{
      from: { version: number; body: string; description: string; metadata: Record<string, unknown> };
      version: number;
      at: string;
      agentId?: string;
      /**
       * It was a waiting update a person applied: undoing it brings the choice back (this update waiting, its link's
       * hash, `editedSinceSource` and `linkBase` as they were).
       */
      waited?: {
        pending: SkillPendingUpdate;
        sourceHash: string | null;
        linkBase: { body: string; description: string; at: string } | null;
        /** `editedSinceSource` then (absent on older rows: the update's `edited`). */
        edited?: boolean;
      };
      /** An agent's change: `editedSinceSource` and `linkBase` before it, as undoing it leaves them. */
      prior?: { edited: boolean; linkBase: { body: string; description: string; at: string } | null };
    }>(),
    createdAt: timestamp({ withTimezone: true }).notNull().defaultNow(),
    updatedAt: timestamp({ withTimezone: true }).notNull().defaultNow(),
    deletedAt: timestamp({ withTimezone: true }),
  },
  (t) => [unique().on(t.orgId, t.slug), index().on(t.orgId)],
);

/** A skill's supporting files (references, templates, examples, images), per version. */
export const skillFiles = pgTable(
  "skill_files",
  {
    id: uuid().primaryKey().defaultRandom(),
    orgId: uuid().notNull(),
    skillId: uuid()
      .notNull()
      .references(() => skills.id, { onDelete: "cascade" }),
    version: integer().notNull(),
    path: text().notNull(),
    size: integer().notNull(),
    mime: text().notNull(),
    /**
     * `stored` (the model may read it: text, images, other files), `script` (kept for the sandbox, never shown) or
     * `ignored` (listed only: a binary past what a skill keeps; size 0 when installed before binaries were kept).
     */
    status: text().notNull(),
    storageConfigId: uuid(),
    blobKey: text(),
    createdAt: timestamp({ withTimezone: true }).notNull().defaultNow(),
  },
  (t) => [unique().on(t.skillId, t.version, t.path), index().on(t.orgId)],
);

/** Which skills an agent has. */
export const agentSkills = pgTable(
  "agent_skills",
  {
    id: uuid().primaryKey().defaultRandom(),
    orgId: uuid().notNull(),
    agentId: uuid().notNull(),
    skillId: uuid()
      .notNull()
      .references(() => skills.id, { onDelete: "cascade" }),
    enabled: boolean().notNull().default(true),
    createdAt: timestamp({ withTimezone: true }).notNull().defaultNow(),
  },
  (t) => [unique().on(t.agentId, t.skillId), index().on(t.orgId)],
);

/**
 * One-shot activation of a canary-scoped native skill read (WP3-B2, task 148). The engine issues and claims a row
 * inside one locked transaction (`contextual-skill-native-read-store.ts`), so no `issued` row outlives it: a
 * completed row is the receipt that exactly one verified body was released. Hashes only; never skill content.
 */
export const skillReadActivations = pgTable(
  "skill_read_activations",
  {
    id: uuid().primaryKey(),
    orgId: uuid().notNull(),
    agentId: uuid().notNull(),
    runId: uuid().notNull(),
    serverStepId: uuid().notNull(),
    toolUseId: text().notNull(),
    bindingHash: text().notNull(),
    skillId: uuid().notNull(),
    skillVersion: integer().notNull(),
    contentHash: text().notNull(),
    purposeHash: text().notNull(),
    sourceProofHash: text().notNull(),
    surfaceHash: text().notNull(),
    envelope: jsonb().notNull(),
    issuedAt: timestamp({ withTimezone: true }).notNull(),
    expiresAt: timestamp({ withTimezone: true }).notNull(),
    revokedAt: timestamp({ withTimezone: true }),
    usedCount: integer().notNull().default(0),
    state: text().notNull().default("issued"),
    completedAt: timestamp({ withTimezone: true }),
    resultHash: text(),
  },
  (t) => [
    unique().on(t.orgId, t.runId, t.toolUseId),
    check(
      "skill_read_activations_expiry",
      sql`${t.expiresAt} > ${t.issuedAt} and ${t.expiresAt} <= ${t.issuedAt} + interval '5 minutes'`,
    ),
    check("skill_read_activations_used_count", sql`${t.usedCount} in (0, 1)`),
    check("skill_read_activations_skill_version", sql`${t.skillVersion} > 0`),
    check(
      "skill_read_activations_state",
      sql`(${t.state} = 'issued' and ${t.usedCount} = 0 and ${t.completedAt} is null and ${t.resultHash} is null)
        or (${t.state} = 'completed' and ${t.usedCount} = 1 and ${t.completedAt} is not null and ${t.resultHash} = ${t.contentHash})`,
    ),
  ],
);

/**
 * A skill version an agent made or changed, saved to the skills repository and reported to a person (SF-19): one row
 * per version. `private` versions (published from a private DM, ADR 0191) are never copied out; their report says so.
 */
export const skillSyncs = pgTable(
  "skill_syncs",
  {
    id: uuid()
      .primaryKey()
      .$defaultFn(() => Bun.randomUUIDv7()),
    orgId: uuid()
      .notNull()
      .references(() => organizations.id, { onDelete: "cascade" }),
    skillId: uuid()
      .notNull()
      .references(() => skills.id, { onDelete: "cascade" }),
    version: integer().notNull(),
    agentId: uuid().references(() => agents.id, { onDelete: "set null" }),
    /** Who hears about it: who asked for the change, who accepted it, else the agent's owner. */
    notifyUserId: text().references(() => users.id, { onDelete: "set null" }),
    /** `update_skill`, `proposal` or `promotion`. */
    via: text().notNull(),
    private: boolean().notNull().default(false),
    /** PENDING, UNKNOWN, SYNCED, REFUSED, FAILED, PRIVATE or SUPERSEDED (a newer version came first). */
    state: text().notNull().default("PENDING"),
    commit: text(),
    reason: text(),
    reportedAt: timestamp({ withTimezone: true }),
    createdAt: timestamp({ withTimezone: true }).notNull().defaultNow(),
  },
  (t) => [unique().on(t.skillId, t.version), index().on(t.orgId)],
);

/**
 * Research an agent brought for a skill (ADR 0215): text only, never loaded or run, with where it came from. It starts
 * `private` to the person behind the run (its source owner, as ADR 0191 keeps a private draft), who releases it for an
 * independent review; a person who manages agents turns it into a candidate skill. Nothing here is a skill.
 */
export const skillResearch = pgTable(
  "skill_research",
  {
    id: uuid()
      .primaryKey()
      .$defaultFn(() => Bun.randomUUIDv7()),
    orgId: uuid()
      .notNull()
      .references(() => organizations.id, { onDelete: "cascade" }),
    agentId: uuid().references(() => agents.id, { onDelete: "set null" }),
    runId: uuid(),
    /** The person behind the run: only they see it until they release it. Null: no person, managers see it. */
    ownerUserId: text().references(() => users.id, { onDelete: "set null" }),
    /** The skill it would change, if any (by id; a new skill has none). */
    targetSkillId: uuid().references(() => skills.id, { onDelete: "set null" }),
    title: text().notNull(),
    /** The proposed text, kept as text: untrusted, never served by `load_skill`, never executed. */
    material: text().notNull(),
    materialSha256: text().notNull(),
    sources: jsonb().$type<SkillResearchSource[]>().notNull().default([]),
    state: text().$type<SkillResearchState>().notNull().default("private"),
    releasedAt: timestamp({ withTimezone: true }),
    releasedByUserId: text().references(() => users.id, { onDelete: "set null" }),
    review: jsonb().$type<SkillResearchReview>(),
    /** The candidate skill a person made from it. */
    candidateSkillId: uuid().references(() => skills.id, { onDelete: "set null" }),
    createdAt: timestamp({ withTimezone: true }).notNull().defaultNow(),
    updatedAt: timestamp({ withTimezone: true }).notNull().defaultNow(),
  },
  (t) => [index().on(t.orgId, t.state)],
);
