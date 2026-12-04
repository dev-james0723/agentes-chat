import { expect, spyOn, test } from "bun:test";
import { createHash } from "node:crypto";
import { chmod, mkdtemp, readFile, realpath, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import {
  COMPUTE_HUB_PROTOCOL,
  COMPUTE_HUB_REQUEST_TIMEOUT_MS,
  COMPUTE_HUB_TIMEOUT_MS,
  HOST_MCP_TIMEOUT_MS,
  type MachineRequest,
} from "@agenteschat/adapters";
import { eq, schema } from "@agenteschat/db";
import {
  bindHostMcp,
  createHostMcpToolSource,
  createRoutine,
  createToolGateway,
  customScope,
  decideApproval,
  getComputeHubStatus,
  insertMessage,
  type MachineCaller,
  parseComputeHubStatus,
  postPersonMessage,
  type RoutineBrief,
} from "@agenteschat/engine";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { setup } from "../../../packages/engine/test/fixtures";
import { handleRequest } from "../runner/handlers";
import { HostMcpManager, profileRevision } from "../runner/host-mcp";

const sha = (value: Uint8Array | string) => createHash("sha256").update(value).digest("hex");

test("Compute Hub runs through the native pinned Host MCP catalog without granting execution", async () => {
  const python = Bun.which("python3");
  if (!python) throw new Error("Python 3 is required for Compute Hub host acceptance");
  const root = await realpath(await mkdtemp(path.join(os.tmpdir(), "ac-compute-hub-")));
  await chmod(root, 0o700);
  const command = await realpath(python);
  const script = await realpath(path.resolve("scripts/compute-hub/compute_hub.py"));
  const p = {
    id: "compute-hub",
    label: "Compute Hub",
    enabled: true,
    kind: "general",
    command,
    args: ["-I", script],
    cwd: root,
    commandSha256: sha(await readFile(command)),
    artifacts: [{ path: script, sha256: sha(await readFile(script)) }],
    envNames: [],
    agents: { agent: { compute_status: "read" } },
    timeoutMs: 20000,
  };
  const registry = path.join(root, "registry.json");
  const raw = JSON.stringify({ version: 1, profiles: [p] });
  await writeFile(registry, raw, { mode: 0o600 });
  const manager = new HostMcpManager({
    home: root,
    machineId: "machine",
    orgId: "org",
    config: { enabled: true, registry, sha256: sha(raw) },
  });
  const binding = {
    orgId: "org",
    machineId: "machine",
    agentId: "agent",
    profileId: p.id,
    revision: profileRevision(p),
  };
  try {
    const result = await manager.request({ ...binding, action: "catalog" });
    expect(result.tools?.map((tool) => tool.name)).toEqual(["compute_status"]);
    await expect(
      manager.request({ ...binding, action: "call", runId: "run", callId: "denied", tool: "run", args: {} }),
    ).rejects.toThrow("denied");
    await expect(manager.request({ ...binding, agentId: "other", action: "catalog" })).rejects.toThrow("denied");
    if (process.env.AC_COMPUTE_LIVE_STATUS === "1") {
      const live = await manager.request({
        ...binding,
        action: "call",
        runId: "run",
        callId: "status",
        tool: "compute_status",
        args: {},
      });
      const parsed = JSON.parse(live.content ?? "{}");
      expect(parsed.state).toBe("balance_verified");
      expect(parsed.dispatch_enabled).toBe(false);
      expect(parsed.additional_spending_allowed).toBe(false);
      expect(typeof parsed.balance_mcu).toBe("number");
    }
  } finally {
    await manager.close();
    await rm(root, { recursive: true, force: true });
  }
}, 30000);

test("Compute Hub reaches the actual engine gateway only after explicit agent grant", async () => {
  const python = Bun.which("python3");
  if (!python) throw new Error("Python 3 is required");
  const f = await setup();
  const root = await realpath(await mkdtemp(path.join(os.tmpdir(), "ac-compute-gateway-")));
  await chmod(root, 0o700);
  const command = await realpath(python);
  const script = await realpath(path.resolve("scripts/compute-hub/compute_hub.py"));
  const machineId = crypto.randomUUID();
  const p = {
    id: "compute-hub",
    label: "Compute Hub",
    enabled: true,
    kind: "general",
    command,
    args: ["-I", script],
    cwd: root,
    commandSha256: sha(await readFile(command)),
    artifacts: [{ path: script, sha256: sha(await readFile(script)) }],
    envNames: [],
    agents: { [f.agent.id]: { compute_status: "read" } },
    timeoutMs: 20000,
  };
  const registry = path.join(root, "registry.json");
  const raw = JSON.stringify({ version: 1, profiles: [p] });
  await writeFile(registry, raw, { mode: 0o600 });
  const manager = new HostMcpManager({
    home: root,
    machineId,
    orgId: f.org.id,
    config: { enabled: true, registry, sha256: sha(raw) },
  });
  try {
    const hub: MachineCaller = {
      status: async (id) => ({
        id,
        orgId: f.org.id,
        name: "fixture",
        online: true,
        execAllowed: false,
        os: "macos",
        protocol: COMPUTE_HUB_PROTOCOL,
        executors: {},
      }),
      call: async (_id, req, options) =>
        (await handleRequest(
          { workspaceReal: root, exec: false, token: "synthetic-fixture-token", hostMcp: manager },
          req,
          { signal: options?.signal ?? new AbortController().signal, output: () => {} },
        )) as never,
    };
    const deps = { db: f.db, hub };
    const bound = await bindHostMcp(deps, f.owner.id, f.org.id, {
      machineId,
      agentId: f.agent.id,
      profileId: p.id,
      revision: profileRevision(p),
    });
    expect(bound).toMatchObject({ tools: 1, grantsCreated: 0 });
    const noGrant = await getComputeHubStatus(deps, f.owner.id, f.org.id);
    expect(noGrant.providers[0]?.state).toBe("no_grant");
    await expect(getComputeHubStatus(deps, "nonmember", f.org.id)).rejects.toThrow();

    const msg = await postPersonMessage({ db: f.db, pubsub: f.pubsub }, f.owner.id, f.org.id, f.general.id, {
      body: "Read compute availability",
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
        status: "running",
      })
      .returning();
    if (!run) throw new Error("run missing");
    const ctx = {
      db: f.db,
      orgId: f.org.id,
      agentId: f.agent.id,
      runId: run.id,
      channelId: f.general.id,
      threadRootId: msg.id,
      triggerMessageId: msg.id,
    };
    const source = createHostMcpToolSource(deps);
    expect(await source.tools(ctx)).toEqual([]);
    await f.db.insert(schema.agentScopes).values({
      orgId: f.org.id,
      agentId: f.agent.id,
      connectionId: bound.id,
      scope: customScope(bound.id, "read"),
    });
    const tools = await source.tools(ctx);
    expect(tools).toHaveLength(1);
    const status = tools[0];
    if (!status) throw new Error("compute status tool missing");
    expect(status.name).toEndWith("compute_status");
    expect(status.sensitive).toBe(false);
    if (process.env.AC_COMPUTE_LIVE_STATUS === "1") {
      const gateway = createToolGateway({ sources: [source] });
      const result = await gateway.invoke(ctx, { toolUseId: "compute-status", name: status.name, input: {} });
      expect(result.type).toBe("result");
      if (result.type !== "result") throw new Error("expected actual status");
      // The native gateway must retain the untrusted external-data envelope.
      const prefix = `<external_data source="${status.name}">\n`;
      const suffix = "\n</external_data>";
      expect(result.output.content).toStartWith(prefix);
      expect(result.output.content).toEndWith(suffix);
      const parsed = JSON.parse(result.output.content.slice(prefix.length, -suffix.length));
      expect(parsed.state).toBe("balance_verified");
      expect(parsed.dispatch_enabled).toBe(false);
      expect(parsed.additional_spending_allowed).toBe(false);
      const dashboard = await getComputeHubStatus(deps, f.owner.id, f.org.id);
      expect(dashboard.providers[0]?.state).toBe("balance_verified");
      expect(typeof dashboard.providers[0]?.balanceMcu).toBe("number");
      expect(dashboard.providers[0]?.dispatchEnabled).toBe(false);
    }
    await f.db.delete(schema.agentScopes).where(eq(schema.agentScopes.connectionId, bound.id));
    expect(await source.tools(ctx)).toEqual([]);
    await expect(status.execute({}, { ...ctx, toolUseId: "revoked" })).rejects.toThrow("revoked");
  } finally {
    await manager.close();
    await f.close();
    await rm(root, { recursive: true, force: true });
  }
}, 45000);

test("compute submit binds exact native identity and snapshot cannot start jobs", async () => {
  const root = await realpath(await mkdtemp(path.join(os.tmpdir(), "ac-compute-dispatch-")));
  await chmod(root, 0o700);
  const command = await realpath(process.execPath);
  const script = await realpath(path.resolve("apps/server/test/fixtures/compute-hub-server.mjs"));
  const p = {
    id: "compute-hub",
    label: "Compute Hub",
    enabled: true,
    kind: "general",
    command,
    args: [script],
    cwd: root,
    commandSha256: sha(await readFile(command)),
    artifacts: [{ path: script, sha256: sha(await readFile(script)) }],
    envNames: [],
    agents: { agent: { compute_status: "read", compute_submit: "approval" }, other: { compute_submit: "read" } },
    timeoutMs: 20000,
  };
  const raw = JSON.stringify({ version: 1, profiles: [p] });
  const registry = path.join(root, "registry.json");
  await writeFile(registry, raw, { mode: 0o600 });
  const manager = new HostMcpManager({
    home: root,
    machineId: "machine",
    orgId: "org",
    config: { enabled: true, registry, sha256: sha(raw) },
  });
  const bound = { orgId: "org", machineId: "machine", agentId: "agent", profileId: p.id, revision: profileRevision(p) };
  const req = {
    ...bound,
    action: "call",
    runId: "run",
    callId: "submit",
    tool: "compute_submit",
    args: { gpu: "T4", recipe: "gpu-smoke" },
  };
  try {
    await expect(manager.request(req)).rejects.toThrow("approval");
    await expect(manager.request({ ...req, approved: true, args: { ...req.args, _job_id: "spoof" } })).rejects.toThrow(
      "compute",
    );
    await expect(manager.request({ ...req, agentId: "other", approved: true })).rejects.toThrow("approval");
    const result = await manager.request({ ...req, approved: true });
    const content = JSON.parse(result.content ?? "{}");
    expect(content.args._job_id).toMatch(/^[a-f0-9]{64}$/);
    expect(content.args.gpu).toBe("T4");
    expect(content.invocation).toBe(1);
    expect(await manager.request({ ...req, approved: true })).toEqual(result);
    const premium = await manager.request({
      ...req,
      approved: true,
      callId: "premium",
      args: { gpu: "G4", recipe: "gpu-smoke" },
    });
    expect(JSON.parse(premium.content ?? "{}").args.gpu).toBe("G4");
    await expect(
      manager.request({ ...req, approved: true, callId: "unsupported", args: { gpu: "B200", recipe: "gpu-smoke" } }),
    ).rejects.toThrow("compute");
    const recipe = "recipe-" + "a".repeat(64);
    const reviewed = await manager.request({
      ...req,
      approved: true,
      callId: "reviewed",
      args: { gpu: "H100", recipe },
    });
    expect(JSON.parse(reviewed.content ?? "{}").args.recipe).toBe(recipe);
    const cpu = await manager.request({
      ...req,
      approved: true,
      callId: "reviewed-cpu",
      args: { gpu: "CPU", recipe },
    });
    expect(JSON.parse(cpu.content ?? "{}").args).toMatchObject({ gpu: "CPU", recipe });
    await expect(
      manager.request({ ...req, approved: true, callId: "cpu-smoke", args: { gpu: "CPU", recipe: "gpu-smoke" } }),
    ).rejects.toThrow("compute");
    await expect(
      manager.request({
        ...req,
        approved: true,
        callId: "invalid-recipe",
        args: { gpu: "H100", recipe: "../private" },
      }),
    ).rejects.toThrow("compute");
    const snapshot = await manager.request({ ...bound, action: "compute_snapshot", actorId: "owner" });
    expect(JSON.parse(snapshot.content ?? "{}").balance_mcu).toBe(500000);
    await expect(
      manager.request({ ...bound, action: "compute_snapshot", actorId: "owner", tool: "compute_submit" }),
    ).rejects.toThrow();
    await expect(
      manager.request({ ...bound, agentId: "other", action: "compute_snapshot", actorId: "owner" }),
    ).rejects.toThrow();
  } finally {
    await manager.close();
    await rm(root, { recursive: true, force: true });
  }
}, 30000);

test("long compute calls require a newly pinned owner profile and leave other MCP deadlines bounded", async () => {
  const root = await realpath(await mkdtemp(path.join(os.tmpdir(), "ac-compute-timeout-")));
  await chmod(root, 0o700);
  const command = await realpath(process.execPath);
  const script = await realpath(path.resolve("apps/server/test/fixtures/compute-hub-server.mjs"));
  const profile = {
    id: "compute-hub",
    label: "Compute Hub",
    enabled: true,
    kind: "general",
    command,
    args: [script],
    cwd: root,
    commandSha256: sha(await readFile(command)),
    artifacts: [{ path: script, sha256: sha(await readFile(script)) }],
    envNames: [],
    agents: { agent: { compute_status: "read", compute_submit: "approval", generic_echo: "read" } },
    timeoutMs: 20000,
  };
  const registry = path.join(root, "registry.json");
  const managers: HostMcpManager[] = [];
  const openManager = async (p: typeof profile) => {
    const raw = JSON.stringify({ version: 1, profiles: [p] });
    await writeFile(registry, raw, { mode: 0o600 });
    const manager = new HostMcpManager({
      home: root,
      machineId: "machine",
      orgId: "org",
      config: { enabled: true, registry, sha256: sha(raw) },
    });
    managers.push(manager);
    return manager;
  };
  const bound = {
    orgId: "org",
    machineId: "machine",
    agentId: "agent",
    profileId: profile.id,
    revision: profileRevision(profile),
  };
  const request = {
    ...bound,
    action: "call",
    runId: "run",
    callId: "short-compute",
    tool: "compute_submit",
    args: { gpu: "CPU", recipe: `recipe-${"a".repeat(64)}` },
    approved: true,
  };
  const connect = spyOn(Client.prototype, "connect");
  const list = spyOn(Client.prototype, "listTools");
  const call = spyOn(Client.prototype, "callTool");
  try {
    const initial = await openManager(profile);
    await initial.request(request);
    expect(call.mock.calls.at(-1)?.[2]?.timeout).toBe(profile.timeoutMs);

    const reviewed = { ...profile, timeoutMs: COMPUTE_HUB_TIMEOUT_MS };
    const upgraded = await openManager(reviewed);
    expect(profileRevision(reviewed)).not.toBe(bound.revision);
    await expect(initial.request({ ...bound, action: "catalog" })).rejects.toThrow("registry");
    await initial.close();
    await expect(upgraded.request({ ...bound, action: "catalog" })).rejects.toThrow("revision");
    const reviewedBound = { ...bound, revision: profileRevision(reviewed) };
    await upgraded.request({ ...reviewedBound, action: "catalog" });
    expect(connect.mock.calls.at(-1)?.[1]?.timeout).toBe(HOST_MCP_TIMEOUT_MS);
    expect(list.mock.calls.at(-1)?.[1]?.timeout).toBe(HOST_MCP_TIMEOUT_MS);
    await upgraded.request({ ...request, ...reviewedBound, callId: "long-compute" });
    expect(call.mock.calls.at(-1)?.[2]?.timeout).toBe(COMPUTE_HUB_TIMEOUT_MS);
    await upgraded.request({ ...reviewedBound, action: "compute_snapshot", actorId: "owner" });
    expect(call.mock.calls.at(-1)?.[2]?.timeout).toBe(HOST_MCP_TIMEOUT_MS);
    for (const tool of ["compute_status", "generic_echo"]) {
      await upgraded.request({ ...request, ...reviewedBound, callId: tool, tool, args: {}, approved: false });
      expect(call.mock.calls.at(-1)?.[2]?.timeout).toBe(HOST_MCP_TIMEOUT_MS);
    }

    for (const invalid of [
      { ...reviewed, id: "ordinary" },
      { ...reviewed, timeoutMs: COMPUTE_HUB_TIMEOUT_MS + 1 },
    ]) {
      const manager = await openManager(invalid);
      await expect(
        manager.request({ action: "profiles", orgId: "org", machineId: "machine", actorId: "owner" }),
      ).rejects.toThrow("profile");
    }
  } finally {
    connect.mockRestore();
    list.mockRestore();
    call.mockRestore();
    await Promise.all(managers.map((manager) => manager.close()));
    await rm(root, { recursive: true, force: true });
  }
}, 30000);

test("compute dashboard rejects untrusted output and never invents numbers or payment authority", () => {
  expect(parseComputeHubStatus('{"state":"balance_verified","balance_mcu":-1}')).toBeNull();
  expect(
    parseComputeHubStatus(
      '{"state":"balance_verified","balance_mcu":100,"rate_mcu":0,"active_assignments":0,"additional_spending_allowed":true}',
    ),
  ).toBeNull();
  const valid = parseComputeHubStatus(
    '{"state":"balance_verified","balance_mcu":594610,"rate_mcu":0,"active_assignments":0,"dispatch_enabled":false,"additional_spending_allowed":false,"subscription_only_verified":false}',
  );
  expect(valid).toMatchObject({
    state: "balance_verified",
    balanceMcu: 594610,
    rateMcu: 0,
    activeAssignments: 0,
    dispatchEnabled: false,
  });
  expect(parseComputeHubStatus('{"state":"authorization_required","additional_spending_allowed":false}')).toMatchObject(
    { state: "authorization_required" },
  );
  expect(
    parseComputeHubStatus(
      '{"state":"balance_verified","balance_mcu":"594610","rate_mcu":0,"active_assignments":0,"additional_spending_allowed":false}',
    ),
  ).toBeNull();
});

test("compute dashboard accepts exact CPU runtime jobs and rejects unknown runtime labels", () => {
  const status = {
    state: "balance_verified",
    balance_mcu: 500000,
    rate_mcu: 0,
    active_assignments: 0,
    dispatch_enabled: false,
    additional_spending_allowed: false,
    jobs: [{ id: "a".repeat(64), gpu: "CPU", state: "held", reserved_mcu: 1000 }],
  };
  expect(parseComputeHubStatus(JSON.stringify(status))?.jobs).toEqual([
    { id: "a".repeat(64), gpu: "CPU", state: "held", reservedMcu: 1000 },
  ]);
  for (const gpu of ["cpu", "B200", "", null]) {
    expect(parseComputeHubStatus(JSON.stringify({ ...status, jobs: [{ ...status.jobs[0], gpu }] }))).toBeNull();
  }
});

test("fixed compute approval is scoped to recipe, runtime, grant and routine; never is not consent", async () => {
  const f = await setup();
  const submittedTimeouts: (number | undefined)[] = [];
  const root = await realpath(await mkdtemp(path.join(os.tmpdir(), "ac-compute-approved-")));
  await chmod(root, 0o700);
  const command = await realpath(process.execPath);
  const script = await realpath(path.resolve("apps/server/test/fixtures/compute-hub-server.mjs"));
  const machineId = crypto.randomUUID();
  const p = {
    id: "compute-hub",
    label: "Compute Hub",
    enabled: true,
    kind: "general",
    command,
    args: [script],
    cwd: root,
    commandSha256: sha(await readFile(command)),
    artifacts: [{ path: script, sha256: sha(await readFile(script)) }],
    envNames: [],
    agents: { [f.agent.id]: { compute_status: "read", compute_submit: "approval" } },
    timeoutMs: 20000,
  };
  const raw = JSON.stringify({ version: 1, profiles: [p] });
  const registry = path.join(root, "registry.json");
  await writeFile(registry, raw, { mode: 0o600 });
  const manager = new HostMcpManager({
    home: root,
    machineId,
    orgId: f.org.id,
    config: { enabled: true, registry, sha256: sha(raw) },
  });
  try {
    const hub: MachineCaller = {
      status: async (id) => ({
        id,
        orgId: f.org.id,
        name: "fixture",
        online: true,
        execAllowed: false,
        os: "macos",
        protocol: COMPUTE_HUB_PROTOCOL,
        executors: {},
      }),
      call: async (_id, req, options) => {
        const request = req as MachineRequest;
        if (request.op === "host_mcp" && request.request.action === "call" && request.request.tool === "compute_submit")
          submittedTimeouts.push(options?.timeoutMs);
        return (await handleRequest(
          { workspaceReal: root, exec: false, token: "synthetic-fixture-token", hostMcp: manager },
          req,
          { signal: options?.signal ?? new AbortController().signal, output: () => {} },
        )) as never;
      },
    };
    const deps = { db: f.db, hub };
    const bound = await bindHostMcp(deps, f.owner.id, f.org.id, {
      machineId,
      agentId: f.agent.id,
      profileId: p.id,
      revision: profileRevision(p),
    });
    await f.db.insert(schema.agentScopes).values({
      orgId: f.org.id,
      agentId: f.agent.id,
      connectionId: bound.id,
      scope: customScope(bound.id, "approval"),
    });
    const source = createHostMcpToolSource(deps);
    const gateway = createToolGateway({ sources: [source] });
    const makeRun = async (brief?: RoutineBrief) => {
      const msg = await insertMessage(f.db, {
        orgId: f.org.id,
        channelId: f.general.id,
        author: { type: "person", userId: f.owner.id },
        body: "Run fixed CUDA smoke",
        ...(brief ? { meta: { routineBrief: brief, background: true } } : {}),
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
          status: "running",
          ...(brief ? { background: true } : {}),
        })
        .returning();
      if (!run) throw new Error("run missing");
      return {
        db: f.db,
        orgId: f.org.id,
        agentId: f.agent.id,
        runId: run.id,
        channelId: f.general.id,
        threadRootId: msg.id,
        triggerMessageId: msg.id,
        ...(brief ? { background: true } : {}),
      };
    };
    const ctx = await makeRun();
    const tool = (await source.tools(ctx)).find((t) => t.name.endsWith("compute_submit"));
    if (!tool) throw new Error("no compute tool");
    expect(tool.hostComputeApproval).toBe(true);
    expect(tool.actions?.({ gpu: "CPU", recipe: "gpu-smoke" })).toBeNull();
    const invoke = (
      c: typeof ctx,
      gpu: "CPU" | "T4" | "L4" | "A100" | "H100" | "G4",
      why?: string,
      recipe = "gpu-smoke",
    ) =>
      gateway.invoke(c, {
        toolUseId: crypto.randomUUID(),
        name: tool.name,
        input: { gpu, recipe, ...(why ? { why } : {}) },
      });
    await f.db.update(schema.agents).set({ approvalsLevel: "risky" }).where(eq(schema.agents.id, f.agent.id));
    const asked = await invoke(ctx, "T4", "Owner authorized one fixed public GPU recipe.");
    if (asked.type !== "approval") throw new Error("expected manual approval: " + JSON.stringify(asked));
    expect(asked.approval.approveAlways?.actions).toEqual(["COMPUTE_GPU_SMOKE_T4"]);
    await decideApproval({ db: f.db, pubsub: f.pubsub }, f.owner.id, f.org.id, asked.approval.id, {
      decision: "approve",
      always: true,
    });
    const [approved] = await f.db.select().from(schema.approvals).where(eq(schema.approvals.id, asked.approval.id));
    if (!approved) throw new Error("approval missing");
    expect((await gateway.executeApproved(ctx, approved)).isError).toBeFalsy();
    const auto = await invoke(await makeRun(), "T4");
    expect(auto.type).toBe("result");
    if (auto.type === "result") expect(auto.output.isError).toBeFalsy();
    const premiumGpu = await invoke(await makeRun(), "H100", "Owner requests a separately authorized premium GPU.");
    if (premiumGpu.type !== "approval") throw new Error("premium GPU must require exact approval");
    expect(premiumGpu.approval.approveAlways?.actions).toEqual(["COMPUTE_GPU_SMOKE_H100"]);
    const reviewedId = "recipe-" + "a".repeat(64);
    const reviewed = await invoke(
      await makeRun(),
      "T4",
      "Reviewed recipe is separate from smoke permission.",
      reviewedId,
    );
    if (reviewed.type !== "approval") throw new Error("reviewed recipe must require distinct approval");
    expect(reviewed.approval.approveAlways?.actions).toEqual(["COMPUTE_RECIPE_" + "A".repeat(64) + "_T4"]);
    await decideApproval({ db: f.db, pubsub: f.pubsub }, f.owner.id, f.org.id, reviewed.approval.id, {
      decision: "approve",
      always: true,
    });
    const cpu = await invoke(await makeRun(), "CPU", "CPU requires its own exact recipe approval.", reviewedId);
    if (cpu.type !== "approval") throw new Error("GPU recipe approval must not authorize CPU");
    expect(cpu.approval.approveAlways?.actions).toEqual(["COMPUTE_RECIPE_" + "A".repeat(64) + "_CPU"]);
    await decideApproval({ db: f.db, pubsub: f.pubsub }, f.owner.id, f.org.id, cpu.approval.id, {
      decision: "approve",
      always: true,
    });
    const cpuAuto = await invoke(await makeRun(), "CPU", undefined, reviewedId);
    expect(cpuAuto.type).toBe("result");
    if (cpuAuto.type === "result") expect(cpuAuto.output.isError).toBeFalsy();
    expect(submittedTimeouts.length).toBeGreaterThan(0);
    expect(submittedTimeouts.every((timeout) => timeout === COMPUTE_HUB_REQUEST_TIMEOUT_MS)).toBe(true);
    await f.db.insert(schema.agentScopes).values({
      orgId: f.org.id,
      agentId: f.agent.id,
      connectionId: bound.id,
      scope: customScope(bound.id, "read"),
    });
    const bridgeCtx = { ...(await makeRun()), bridge: { machineId } };
    const bridgeTools = await source.tools(bridgeCtx);
    expect(bridgeTools.some((candidate) => candidate.name === tool.name)).toBe(false);
    const status = bridgeTools.find((candidate) => candidate.name.endsWith("compute_status"));
    if (!status) throw new Error("bridge must retain compute status");
    const beforeBridge = submittedTimeouts.length;
    expect((await status.execute({}, { ...bridgeCtx, toolUseId: "bridge-status" })).isError).toBe(false);
    await expect(
      tool.execute(
        { gpu: "CPU", recipe: reviewedId },
        { ...bridgeCtx, toolUseId: "cached-bridge-compute", approved: true },
      ),
    ).rejects.toThrow("computer-brain MCP bridge");
    const bridgeCall = await invoke(bridgeCtx, "CPU", undefined, reviewedId);
    expect(bridgeCall.type).toBe("result");
    if (bridgeCall.type === "result") expect(bridgeCall.output.isError).toBe(true);
    const directoryCtx = { ...bridgeCtx, loadedGroups: ["*"] };
    expect((await gateway.list(directoryCtx)).some((candidate) => candidate.name === "use_tool")).toBe(true);
    const directoryCall = await gateway.invoke(directoryCtx, {
      toolUseId: "directory-bridge-compute",
      name: "use_tool",
      input: { tool: tool.name, arguments: { gpu: "CPU", recipe: reviewedId } },
    });
    expect(directoryCall.type).toBe("result");
    if (directoryCall.type === "result") expect(directoryCall.output.isError).toBe(true);
    expect(submittedTimeouts).toHaveLength(beforeBridge);
    const otherCpuRecipe = await invoke(
      await makeRun(),
      "CPU",
      "Another CPU recipe must be separately reviewed.",
      "recipe-" + "b".repeat(64),
    );
    if (otherCpuRecipe.type !== "approval") throw new Error("CPU approval must remain recipe-specific");
    expect(otherCpuRecipe.approval.approveAlways?.actions).toEqual(["COMPUTE_RECIPE_" + "B".repeat(64) + "_CPU"]);
    const gpuFromCpu = await invoke(
      await makeRun(),
      "L4",
      "CPU approval must not authorize another runtime.",
      reviewedId,
    );
    if (gpuFromCpu.type !== "approval") throw new Error("CPU recipe approval must not authorize a GPU");
    expect(gpuFromCpu.approval.approveAlways?.actions).toEqual(["COMPUTE_RECIPE_" + "A".repeat(64) + "_L4"]);
    const otherGpu = await invoke(
      await makeRun(),
      "L4",
      "The requested hardware is different and requires a fresh explicit approval.",
    );
    if (otherGpu.type !== "approval") throw new Error("different GPU: " + JSON.stringify(otherGpu));
    await f.db.update(schema.agents).set({ approvalsLevel: "never" }).where(eq(schema.agents.id, f.agent.id));
    expect(
      (await invoke(await makeRun(), "L4", "An agent never-ask preference is not permission to allocate this GPU."))
        .type,
    ).toBe("approval");
    await f.db.update(schema.agents).set({ approvalsLevel: "risky" }).where(eq(schema.agents.id, f.agent.id));
    const routine = await createRoutine({ db: f.db, pubsub: f.pubsub, context: f.context }, f.owner.id, f.org.id, {
      agentId: f.agent.id,
      prompt: "Run fixed public L4 smoke",
      target: { type: "channel", channelId: f.general.id },
      trigger: { type: "schedule", phrase: "0 9 * * 1" },
      ownActions: ["COMPUTE_GPU_SMOKE_L4"],
    });
    const routineCtx = () =>
      makeRun({
        routineId: routine.id,
        routineRunId: crypto.randomUUID(),
        name: "Compute smoke",
        creatorUserId: f.owner.id,
        deliverTo: { channelId: f.general.id, threadId: null },
        access: "act",
        report: "when_new",
        trigger: "schedule",
        dueAt: new Date().toISOString(),
      });
    const scheduled = await invoke(await routineCtx(), "L4");
    expect(scheduled.type).toBe("result");
    if (scheduled.type === "result") expect(scheduled.output.isError).toBeFalsy();
    await f.db.update(schema.routines).set({ ownActions: [] }).where(eq(schema.routines.id, routine.id));
    expect(
      (
        await invoke(
          await routineCtx(),
          "L4",
          "The owner removed this routine authorization, so request fresh approval.",
        )
      ).type,
    ).toBe("approval");
  } finally {
    await manager.close();
    await f.close();
    await rm(root, { recursive: true, force: true });
  }
}, 45000);
