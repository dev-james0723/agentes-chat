// Deterministic stdio test fixture; never touches a provider or credentials.
import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { CallToolRequestSchema, ListToolsRequestSchema } from "@modelcontextprotocol/sdk/types.js";

const server = new Server({ name: "compute-test", version: "1" }, { capabilities: { tools: {} } });
let count = 0;
server.setRequestHandler(ListToolsRequestSchema, async () => ({
  tools: [
    {
      name: "compute_status",
      inputSchema: { type: "object", additionalProperties: false },
      annotations: { readOnlyHint: true },
    },
    {
      name: "compute_submit",
      inputSchema: {
        type: "object",
        properties: {
          gpu: { enum: ["CPU", "T4", "L4", "A100", "H100", "G4"] },
          recipe: { enum: ["gpu-smoke", "recipe-" + "a".repeat(64), "recipe-" + "b".repeat(64)] },
        },
        required: ["gpu", "recipe"],
        additionalProperties: false,
      },
    },
  ],
}));
server.setRequestHandler(CallToolRequestSchema, async ({ params }) => ({
  content: [
    {
      type: "text",
      text: JSON.stringify(
        params.name === "compute_status"
          ? {
              state: "balance_verified",
              balance_mcu: 500000,
              rate_mcu: 0,
              active_assignments: 0,
              dispatch_enabled: false,
              additional_spending_allowed: false,
              subscription_only_verified: false,
            }
          : { args: params.arguments, invocation: ++count },
      ),
    },
  ],
}));
await server.connect(new StdioServerTransport());
