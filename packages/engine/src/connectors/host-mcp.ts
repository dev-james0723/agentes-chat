import { randomUUID } from "node:crypto";
import {
  COMPUTE_HUB_PROTOCOL,
  COMPUTE_HUB_REQUEST_TIMEOUT_MS,
  HOST_MCP_PROTOCOL,
  HOST_MCP_TIMEOUT_MS,
  type HostMcpBinding,
  type HostMcpRequest,
  type HostMcpTool,
} from "@agenteschat/adapters";
import { and, type Database, eq, isNull, schema } from "@agenteschat/db";
import { recordAudit } from "../audit";
import { ForbiddenError, ValidationError } from "../errors";
import type { MachineCaller } from "../machine-hub";
import { requirePermission } from "../organizations";
import type { ToolContext, ToolDefinition, ToolSource } from "../tools/types";
import { customScope } from "./custom";
import { exposedToolName } from "./mcp";

const { connectorConnections, customTools, agentScopes, agentRuns } = schema;
export const MACHINE_MCP_AUTH = "machine_mcp";
export interface HostMcpDeps {
  db: Database;
  hub: MachineCaller;
}
/** Only dedicated human-admin binding can create this discriminated identity. Never fetched as a URL. */
export function hostMcpAddress(machineId: string, profileId: string, revision: string) {
  if (
    !/^[A-Za-z0-9_-]{1,100}$/.test(machineId) ||
    !/^[A-Za-z0-9_-]{1,100}$/.test(profileId) ||
    !/^[a-f0-9]{64}$/.test(revision)
  )
    throw new ValidationError("Invalid host MCP identity");
  return `machine-mcp://${machineId}/${profileId}/${revision}`;
}
export function hostMcpIdentity(address: string) {
  const m = /^machine-mcp:\/\/([A-Za-z0-9_-]{1,100})\/([A-Za-z0-9_-]{1,100})\/([a-f0-9]{64})$/.exec(address);
  if (!m) throw new ValidationError("Invalid host MCP identity");
  return { machineId: m[1]!, profileId: m[2]!, revision: m[3]! };
}
async function machine(deps: HostMcpDeps, orgId: string, machineId: string, minimum = HOST_MCP_PROTOCOL) {
  const s = await deps.hub.status(machineId);
  if (!s || s.orgId !== orgId) throw new ForbiddenError("Host MCP machine binding mismatch");
  if (!s.online || s.protocol < minimum) throw new ValidationError("Host MCP runner is offline or needs an update");
}
export async function listHostMcpProfiles(deps: HostMcpDeps, actorId: string, orgId: string, machineId: string) {
  await requirePermission(deps.db, actorId, orgId, "manage_connectors");
  await machine(deps, orgId, machineId);
  return deps.hub.call(machineId, { op: "host_mcp", request: { action: "profiles", actorId, orgId, machineId } });
}
/** Initial binding creates no agent grants. Registry policy and explicit per-agent grants must both permit calls. */
export async function bindHostMcp(
  deps: HostMcpDeps,
  actorId: string,
  orgId: string,
  input: { machineId: string; profileId: string; revision: string; agentId: string },
) {
  await requirePermission(deps.db, actorId, orgId, "manage_connectors");
  await machine(deps, orgId, input.machineId);
  const serverUrl = hostMcpAddress(input.machineId, input.profileId, input.revision);
  const profiles = await listHostMcpProfiles(deps, actorId, orgId, input.machineId);
  const p = profiles.profiles?.find((p) => p.id === input.profileId && p.revision === input.revision && p.enabled);
  if (!p) throw new ValidationError("Owner profile is disabled or changed");
  const [agent] = await deps.db
    .select({ id: schema.agents.id })
    .from(schema.agents)
    .where(and(eq(schema.agents.id, input.agentId), eq(schema.agents.orgId, orgId)));
  if (!agent) throw new ForbiddenError("Host MCP agent binding mismatch");
  const catalog = await deps.hub.call(input.machineId, {
    op: "host_mcp",
    agent: { id: input.agentId, handle: "agent" },
    request: { ...input, orgId, action: "catalog" },
  });
  if (!catalog.tools) throw new ValidationError("Host MCP catalog missing");
  const tools = catalog.tools;
  const [old] = await deps.db
    .select()
    .from(connectorConnections)
    .where(
      and(
        eq(connectorConnections.orgId, orgId),
        eq(connectorConnections.authType, MACHINE_MCP_AUTH),
        eq(connectorConnections.serverUrl, serverUrl),
        isNull(connectorConnections.revokedAt),
      ),
    );
  const id = old?.id ?? randomUUID();
  await deps.db.transaction(async (tx) => {
    if (!old)
      await tx.insert(connectorConnections).values({
        id,
        orgId,
        connector: `custom:${id}`,
        serverUrl,
        label: p.label,
        toolPrefix: `host_${id.replaceAll("-", "").slice(0, 12)}`,
        authType: MACHINE_MCP_AUTH,
        createdByUserId: actorId,
        reviewedAt: new Date(),
      });
    // This is an upper ceiling for UI permissions. Per-agent registry policy is checked afresh by runner and source.
    for (const t of tools)
      await tx
        .insert(customTools)
        .values({
          orgId,
          connectionId: id,
          name: t.name,
          description: t.description,
          label: t.name,
          access: t.access,
          sensitive: t.access !== "read",
          confirmedAt: new Date(),
        })
        .onConflictDoUpdate({
          target: [customTools.connectionId, customTools.name],
          set: {
            description: t.description,
            removedAt: null,
          },
        });
    await recordAudit(tx, {
      orgId,
      actor: { type: "person", id: actorId },
      action: "connector.host_mcp_bound",
      target: { type: "connector_connection", id },
      details: {
        machineId: input.machineId,
        profileId: input.profileId,
        revision: input.revision,
        tools: tools.length,
      },
    });
  });
  return { id, label: p.label, tools: catalog.tools.length, grantsCreated: 0 as const };
}
export async function manageHostMcp(
  deps: HostMcpDeps,
  actorId: string,
  orgId: string,
  connectionId: string,
  input: {
    action: "close" | "reconcile";
    agentId: string;
    runId?: string;
    callId?: string;
    decision?: "observed_completed" | "observed_not_executed";
  },
) {
  await requirePermission(deps.db, actorId, orgId, "manage_connectors");
  const [c] = await deps.db
    .select()
    .from(connectorConnections)
    .where(
      and(
        eq(connectorConnections.orgId, orgId),
        eq(connectorConnections.id, connectionId),
        eq(connectorConnections.authType, MACHINE_MCP_AUTH),
        isNull(connectorConnections.revokedAt),
      ),
    );
  if (!c) throw new ForbiddenError("Host MCP connection binding mismatch");
  const [agent] = await deps.db
    .select({ id: schema.agents.id })
    .from(schema.agents)
    .where(and(eq(schema.agents.id, input.agentId), eq(schema.agents.orgId, orgId)));
  if (!agent) throw new ForbiddenError("Host MCP agent binding mismatch");
  const target = hostMcpIdentity(c.serverUrl);
  await machine(deps, orgId, target.machineId);
  const bound = { ...target, orgId, agentId: input.agentId };
  let request: HostMcpRequest;
  if (input.action === "close") request = { ...bound, action: "close" };
  else {
    if (!input.runId || !input.callId || !input.decision)
      throw new ValidationError("Reconciliation needs the exact run, call and observed decision");
    request = {
      ...bound,
      actorId,
      action: "reconcile",
      runId: input.runId,
      callId: input.callId,
      decision: input.decision,
    };
  }
  const out = await deps.hub.call(target.machineId, {
    op: "host_mcp",
    agent: { id: input.agentId, handle: "agent" },
    request,
  });
  await recordAudit(deps.db, {
    orgId,
    actor: { type: "person", id: actorId },
    action: `connector.host_mcp_${input.action}`,
    target: { type: "connector_connection", id: connectionId },
    details: { ...input },
  });
  return out;
}
async function active(deps: HostMcpDeps, ctx: ToolContext) {
  const [r] = await deps.db
    .select({ id: agentRuns.id })
    .from(agentRuns)
    .where(
      and(
        eq(agentRuns.id, ctx.runId),
        eq(agentRuns.orgId, ctx.orgId),
        eq(agentRuns.agentId, ctx.agentId),
        eq(agentRuns.status, "running"),
      ),
    );
  if (!r) throw new ForbiddenError("Host MCP run binding is inactive");
}
export function createHostMcpToolSource(deps: HostMcpDeps): ToolSource {
  return {
    name: "host-mcp",
    async tools(ctx) {
      const connections = await deps.db
        .select()
        .from(connectorConnections)
        .where(
          and(
            eq(connectorConnections.orgId, ctx.orgId),
            eq(connectorConnections.authType, MACHINE_MCP_AUTH),
            eq(connectorConnections.status, "active"),
            isNull(connectorConnections.revokedAt),
          ),
        );
      const out: ToolDefinition[] = [];
      for (const c of connections) {
        // Existing “all tools” grants do not silently enroll an agent into host processes.
        const grants = await deps.db
          .select()
          .from(agentScopes)
          .where(
            and(
              eq(agentScopes.orgId, ctx.orgId),
              eq(agentScopes.agentId, ctx.agentId),
              eq(agentScopes.connectionId, c.id),
            ),
          );
        if (grants.length === 0) continue;
        try {
          const target = hostMcpIdentity(c.serverUrl);
          await machine(
            deps,
            ctx.orgId,
            target.machineId,
            target.profileId === "compute-hub" ? COMPUTE_HUB_PROTOCOL : HOST_MCP_PROTOCOL,
          );
          const bound: HostMcpBinding = { ...target, orgId: ctx.orgId, agentId: ctx.agentId };
          const catalog = await deps.hub.call(
            target.machineId,
            { op: "host_mcp", agent: { id: ctx.agentId, handle: "agent" }, request: { ...bound, action: "catalog" } },
            { signal: ctx.signal },
          );
          const exposed = (catalog.tools ?? []).map((t) => exposedToolName(c.toolPrefix, t.name));
          if (new Set(exposed).size !== exposed.length)
            throw new ValidationError("Host MCP tool names collide. The owner must review them");
          const rows = await deps.db
            .select()
            .from(customTools)
            .where(and(eq(customTools.connectionId, c.id), isNull(customTools.removedAt)));
          const classified = new Map(rows.map((r) => [r.name, r]));
          for (const tool of catalog.tools ?? []) {
            const row = classified.get(tool.name);
            if (!row || row.access === "off" || !row.access || tool.access === "off") continue;
            if (bound.profileId === "compute-hub" && tool.name === "compute_submit" && tool.access !== "approval")
              continue;
            if (ctx.bridge && bound.profileId === "compute-hub" && tool.name === "compute_submit") continue;
            const access = tool.access === "approval" || row.sensitive || row.access !== "read" ? "approval" : "read";
            const scope = customScope(c.id, access);
            if (!grants.some((g) => g.scope === scope)) continue;
            out.push(definition(c, tool, bound, scope, access === "approval"));
          }
        } catch {
          /* An unavailable/changed/disabled profile exposes no tool, never a remote URL fallback. */
        }
      }
      return out;
    },
  };
  function definition(
    c: typeof connectorConnections.$inferSelect,
    tool: HostMcpTool,
    bound: HostMcpBinding,
    scope: string,
    sensitive: boolean,
  ): ToolDefinition {
    const fixedCompute =
      bound.profileId === "compute-hub" && tool.name === "compute_submit" && tool.access === "approval";
    return {
      name: exposedToolName(c.toolPrefix, tool.name),
      description: `[${c.label}] ${tool.description}`.slice(0, 1024),
      inputSchema: tool.inputSchema,
      scope,
      connectionId: c.id,
      connector: { key: `mcp:${c.id}`, via: "mcp", tool: tool.name },
      connectorLabel: c.label,
      toolPrefix: c.toolPrefix,
      sensitive,
      ...(fixedCompute
        ? {
            hostComputeApproval: true as const,
            ahead: true,
            actions: (args: Record<string, unknown>) => {
              if (!isComputeRuntime(args.gpu) || typeof args.recipe !== "string") return null;
              if (args.recipe === "gpu-smoke") return isComputeGpu(args.gpu) ? [`COMPUTE_GPU_SMOKE_${args.gpu}`] : null;
              if (!/^recipe-[a-f0-9]{64}$/.test(args.recipe)) return null;
              return [`COMPUTE_RECIPE_${args.recipe.slice(7).toUpperCase()}_${args.gpu}`];
            },
          }
        : {}),
      external: true,
      async execute(args, ctx) {
        if (ctx.orgId !== bound.orgId || ctx.agentId !== bound.agentId || !ctx.toolUseId)
          throw new ForbiddenError("Host MCP call binding mismatch");
        // Computer-brain adapters have shorter independent deadlines and replay retention.
        // Refuse before dispatch, including a cached tool or directory-mediated invocation.
        if (fixedCompute && ctx.bridge)
          throw new ForbiddenError("Compute dispatch is unavailable through the computer-brain MCP bridge");
        const [current] = await deps.db
          .select({ id: connectorConnections.id })
          .from(connectorConnections)
          .where(
            and(
              eq(connectorConnections.id, c.id),
              eq(connectorConnections.orgId, ctx.orgId),
              eq(connectorConnections.authType, MACHINE_MCP_AUTH),
              eq(connectorConnections.serverUrl, c.serverUrl),
              eq(connectorConnections.status, "active"),
              isNull(connectorConnections.revokedAt),
            ),
          );
        const [grant] = await deps.db
          .select({ id: agentScopes.agentId })
          .from(agentScopes)
          .where(
            and(
              eq(agentScopes.orgId, ctx.orgId),
              eq(agentScopes.agentId, ctx.agentId),
              eq(agentScopes.connectionId, c.id),
              eq(agentScopes.scope, scope),
            ),
          );
        if (!current || !grant) throw new ForbiddenError("Host MCP connection or grant binding was revoked");
        const [currentTool] = await deps.db
          .select()
          .from(customTools)
          .where(
            and(
              eq(customTools.connectionId, c.id),
              eq(customTools.orgId, ctx.orgId),
              eq(customTools.name, tool.name),
              isNull(customTools.removedAt),
            ),
          );
        if (!currentTool || !["read", "write", "approval"].includes(currentTool.access ?? ""))
          throw new ForbiddenError("Host MCP tool policy is off or removed");
        const currentAccess =
          tool.access === "approval" || currentTool.sensitive || currentTool.access !== "read" ? "approval" : "read";
        if (customScope(c.id, currentAccess) !== scope || (currentAccess === "approval" && ctx.approved !== true))
          throw new ForbiddenError("Host MCP tool policy changed. Reload the tools and get a current approval");
        await active(deps, ctx);
        await machine(
          deps,
          ctx.orgId,
          bound.machineId,
          bound.profileId === "compute-hub" ? COMPUTE_HUB_PROTOCOL : HOST_MCP_PROTOCOL,
        );
        const reply = await deps.hub.call(
          bound.machineId,
          {
            op: "host_mcp",
            agent: { id: ctx.agentId, handle: "agent" },
            request: {
              ...bound,
              action: "call",
              runId: ctx.runId,
              callId: ctx.toolUseId,
              tool: tool.name,
              args,
              approved: ctx.approved === true,
            },
          },
          { signal: ctx.signal, timeoutMs: fixedCompute ? COMPUTE_HUB_REQUEST_TIMEOUT_MS : HOST_MCP_TIMEOUT_MS },
        );
        if (typeof reply.content !== "string" || typeof reply.isError !== "boolean")
          throw new ValidationError("Host MCP result missing");
        return { content: reply.content, isError: reply.isError, images: reply.images };
      },
    };
  }
}

export type ComputeHubState =
  | "balance_verified"
  | "authorization_required"
  | "unavailable"
  | "no_grant"
  | "offline"
  | "upgrade_required";
const COMPUTE_GPUS = ["T4", "L4", "A100", "H100", "G4"] as const;
export type ComputeGpu = (typeof COMPUTE_GPUS)[number];
const isComputeGpu = (gpu: unknown): gpu is ComputeGpu =>
  typeof gpu === "string" && (COMPUTE_GPUS as readonly string[]).includes(gpu);
export type ComputeRuntime = ComputeGpu | "CPU";
const isComputeRuntime = (runtime: unknown): runtime is ComputeRuntime => runtime === "CPU" || isComputeGpu(runtime);
export type ComputeHubJob = {
  id: string;
  gpu: ComputeRuntime;
  state: "held" | "running" | "unknown" | "settlement_pending" | "settled" | "released";
  reservedMcu: number;
};
export interface ComputeHubObservation {
  state: ComputeHubState;
  balanceMcu?: number;
  rateMcu?: number;
  activeAssignments?: number;
  dispatchEnabled?: boolean;
  admissionReady?: boolean;
  capMcu?: number;
  reservedMcu?: number;
  activeJobs?: number;
  settlementPendingJobs?: number;
  unknownJobs?: number;
  jobs?: ComputeHubJob[];
}
export interface ComputeHubProviderView extends ComputeHubObservation {
  connectionId: string;
  label: string;
  observedAt?: string;
}

const computeAmount = (n: unknown): n is number =>
  typeof n === "number" && Number.isSafeInteger(n) && n >= 0 && n <= 1_000_000_000_000;
const computeObject = (v: unknown): v is Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v);

/** Outside data is parsed into a closed shape. No raw provider text, paths, tokens or payment claims reach the dashboard. */
export function parseComputeHubStatus(text: string): ComputeHubObservation | null {
  if (text.length > 65536) return null;
  let v: unknown;
  try {
    v = JSON.parse(text);
  } catch {
    return null;
  }
  if (!computeObject(v) || v.additional_spending_allowed !== false) return null;
  if (v.state === "authorization_required" || v.state === "unavailable")
    return { state: v.state, dispatchEnabled: false };
  if (
    v.state !== "balance_verified" ||
    !computeAmount(v.balance_mcu) ||
    !computeAmount(v.rate_mcu) ||
    !computeAmount(v.active_assignments) ||
    typeof v.dispatch_enabled !== "boolean"
  )
    return null;
  const out: ComputeHubObservation = {
    state: "balance_verified",
    balanceMcu: v.balance_mcu,
    rateMcu: v.rate_mcu,
    activeAssignments: v.active_assignments,
    dispatchEnabled: v.dispatch_enabled && v.billing_mode === "existing_cu_only",
  };
  out.admissionReady = out.dispatchEnabled && v.admission_ready === true;
  const fields = [
    ["capMcu", "cap_mcu"],
    ["reservedMcu", "reserved_mcu"],
    ["activeJobs", "active_jobs"],
    ["settlementPendingJobs", "settlement_pending_jobs"],
    ["unknownJobs", "unknown_jobs"],
  ] as const;
  for (const [target, source] of fields) {
    const value = v[source];
    if (value !== undefined) {
      if (!computeAmount(value)) return null;
      out[target] = value;
    }
  }
  if (v.jobs !== undefined) {
    if (!Array.isArray(v.jobs) || v.jobs.length > 12) return null;
    const jobs: ComputeHubJob[] = [];
    for (const job of v.jobs) {
      if (
        !computeObject(job) ||
        typeof job.id !== "string" ||
        !/^[a-f0-9]{64}$/.test(job.id) ||
        !isComputeRuntime(job.gpu) ||
        !computeAmount(job.reserved_mcu) ||
        typeof job.state !== "string" ||
        !["held", "running", "unknown", "settlement_pending", "settled", "released"].includes(job.state)
      )
        return null;
      jobs.push({
        id: job.id,
        gpu: job.gpu,
        state: job.state as ComputeHubJob["state"],
        reservedMcu: job.reserved_mcu,
      });
    }
    out.jobs = jobs;
  }
  return out;
}

/** Read an owner-reviewed compute profile, only where a current explicit read grant exists. No synthetic agent run. */
export async function getComputeHubStatus(
  deps: HostMcpDeps,
  actorId: string,
  orgId: string,
): Promise<{ providers: ComputeHubProviderView[] }> {
  await requirePermission(deps.db, actorId, orgId, "manage_connectors");
  await requirePermission(deps.db, actorId, orgId, "view_usage");
  const rows = await deps.db
    .select()
    .from(connectorConnections)
    .where(
      and(
        eq(connectorConnections.orgId, orgId),
        eq(connectorConnections.authType, MACHINE_MCP_AUTH),
        eq(connectorConnections.status, "active"),
        isNull(connectorConnections.revokedAt),
      ),
    );
  const providers: ComputeHubProviderView[] = [];
  for (const c of rows) {
    let target: ReturnType<typeof hostMcpIdentity>;
    try {
      target = hostMcpIdentity(c.serverUrl);
    } catch {
      continue;
    }
    if (target.profileId !== "compute-hub") continue;
    const base = { connectionId: c.id, label: c.label };
    const [tool] = await deps.db
      .select({ name: customTools.name })
      .from(customTools)
      .where(
        and(
          eq(customTools.orgId, orgId),
          eq(customTools.connectionId, c.id),
          eq(customTools.name, "compute_status"),
          eq(customTools.access, "read"),
          eq(customTools.sensitive, false),
          isNull(customTools.removedAt),
        ),
      );
    const [grant] = await deps.db
      .select({ agentId: agentScopes.agentId })
      .from(agentScopes)
      .innerJoin(
        schema.agents,
        and(
          eq(schema.agents.orgId, orgId),
          eq(schema.agents.id, agentScopes.agentId),
          isNull(schema.agents.archivedAt),
          isNull(schema.agents.deletedAt),
        ),
      )
      .where(
        and(
          eq(agentScopes.orgId, orgId),
          eq(agentScopes.connectionId, c.id),
          eq(agentScopes.scope, customScope(c.id, "read")),
        ),
      )
      .limit(1);
    if (!tool || !grant) {
      providers.push({ ...base, state: "no_grant" });
      continue;
    }
    try {
      const status = await deps.hub.status(target.machineId);
      if (!status || status.orgId !== orgId || !status.online) {
        providers.push({ ...base, state: "offline" });
        continue;
      }
      if (status.protocol < COMPUTE_HUB_PROTOCOL) {
        providers.push({ ...base, state: "upgrade_required" });
        continue;
      }
      const reply = await deps.hub.call(
        target.machineId,
        {
          op: "host_mcp",
          agent: { id: grant.agentId, handle: "agent" },
          request: { ...target, orgId, agentId: grant.agentId, action: "compute_snapshot", actorId },
        },
        { timeoutMs: 25000 },
      );
      const parsed =
        typeof reply.content === "string" && reply.isError === false ? parseComputeHubStatus(reply.content) : null;
      providers.push(
        parsed ? { ...base, ...parsed, observedAt: new Date().toISOString() } : { ...base, state: "unavailable" },
      );
    } catch {
      providers.push({ ...base, state: "unavailable" });
    }
  }
  return { providers };
}
