import { afterEach, expect, test } from "bun:test";
import { setupDom } from "@agenteschat/ui/testing/dom";

setupDom();

import type { ComputeHubStatus } from "@agenteschat/client";
import { cleanup } from "@testing-library/react";
import { createFakeApi, ORG_ID, seedState } from "./fake-api";
import { renderApp, screen, settle, showIn } from "./render";

afterEach(() => cleanup());

test("Compute Hub displays only observed account values and distinguishes local dispatch policy", async () => {
  const api = createFakeApi(seedState());
  const data: ComputeHubStatus = {
    providers: [
      {
        connectionId: "fixture",
        label: "Google Colab",
        state: "balance_verified",
        observedAt: "2026-11-23T22:00:00Z",
        balanceMcu: 594610,
        rateMcu: 0,
        activeAssignments: 0,
        dispatchEnabled: false,
        reservedMcu: 1000,
        capMcu: 2000,
        settlementPendingJobs: 1,
        unknownJobs: 0,
        jobs: [{ id: "a".repeat(64), gpu: "T4", state: "settlement_pending", reservedMcu: 1000 }],
      },
    ],
  };
  api.customConnectors.computeHubStatus = async () => data;
  const { services } = await renderApp(`/org/${ORG_ID}/settings/usage`, { api });
  await showIn(services, "en");
  await settle(6);
  expect(screen().getByRole("heading", { name: "AC Compute Hub" })).toBeTruthy();
  expect(document.querySelector(".compute-provider__balance")?.textContent).toBe("594.61 CU");
  expect(screen().getByText("Read-only")).toBeTruthy();
  expect(screen().getByText("Settlement pending · 1 CU")).toBeTruthy();
});

test("Compute Hub does not render a synthetic balance when provider is unavailable", async () => {
  const api = createFakeApi(seedState());
  api.customConnectors.computeHubStatus = async () => ({
    providers: [{ connectionId: "fixture", label: "Google Colab", state: "offline" }],
  });
  const { services } = await renderApp(`/org/${ORG_ID}/settings/usage`, { api });
  await showIn(services, "en");
  await settle(6);
  expect(screen().getByText("Host offline")).toBeTruthy();
  expect(screen().queryByText("Available balance")).toBeNull();
});
