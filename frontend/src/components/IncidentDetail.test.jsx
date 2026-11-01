// G1 WS-E: contacts to call, escalation with managers notified, append-only evidence, seal.
import React from "react";
const mockCareExecute = jest.fn();
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: options => ({
  read: require("../lib/api").api.get, disabled: false, locked: false, pending: null, busy: false, recovery: { status: "inactive" }, requestConfig: {}, capture: () => () => true,
  guardLeave: action => action(), execute: async (action, data) => { const result = await mockCareExecute(action, data); if (result) await options.onSuccess?.(result.data, action); return result; }
}) }));
beforeEach(() => { mockCareExecute.mockReset(); mockCareExecute.mockResolvedValue({ data: { ok: true } }); });

import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s, fmtTime: () => "" }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import IncidentDetail from "./IncidentDetail";

const detail = (over = {}) => ({
  id: "i1", title: "Comet loose in the lane", status: "open", horse_name: "Comet", escalations: [], evidence: [],
  escalation_levels: ["manager", "owner", "vet", "emergency_services"],
  emergency_contacts: [{ id: "c1", scope: "horse", person_name: "Olive Owner", relationship: "owner", phone: "555-0100", priority: 1 }, { id: "c2", scope: "barn", person_name: "Dr Vet", relationship: "vet", phone: "555-0200", priority: 1 }],
  ...over,
});

test("a groom sees who to call, escalates, and adds a statement, but cannot resolve or preserve", async () => {
  useAuth.mockReturnValue({ user: { role: "groom" } });
  api.get.mockResolvedValue({ data: detail() });
  api.post.mockResolvedValue({ data: {} });
  render(<IncidentDetail incidentId="i1" />);
  expect(await screen.findByTestId("incident-call-c1")).toHaveAttribute("href", "tel:555-0100");
  expect(screen.getByTestId("incident-contact-c1")).toHaveTextContent("Comet's contact");
  expect(screen.queryByTestId("incident-resolve-submit")).not.toBeInTheDocument();
  expect(screen.queryByTestId("incident-preserve")).not.toBeInTheDocument();
  await userEvent.selectOptions(screen.getByTestId("incident-escalate-level"), "vet");
  await userEvent.type(screen.getByTestId("incident-escalate-note"), "Cut on the near fore, bleeding");
  await userEvent.click(screen.getByTestId("incident-escalate-submit"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalledWith("escalate", { level: "vet", note: "Cut on the near fore, bleeding" }));
  await userEvent.type(screen.getByTestId("incident-evidence-text"), "Saw him jump the gate at 6:10");
  await userEvent.click(screen.getByTestId("incident-evidence-submit"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalledWith("evidence", { kind: "statement", text: "Saw him jump the gate at 6:10" }));
});

test("a manager resolves and preserves; a sealed incident shows the seal and marks later evidence", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  api.get.mockResolvedValue({ data: detail({ preserved_at: "2026-09-23", preserved_by_name: "Ada", preserved_evidence_count: 1, preserved_evidence_ids: ["e1"], preserved_chain_sha256: "abcdef0123456789",
    evidence: [{ id: "e1", kind: "statement", text: "First", recorded_by_name: "Gus", recorded_at: "2026-09-23", sha256: "1111111111aa" }, { id: "e2", kind: "link", url: "https://x/y.jpg", recorded_by_name: "Gus", recorded_at: "2026-09-23", sha256: "2222222222bb" }] }) });
  api.post.mockResolvedValue({ data: {} });
  render(<IncidentDetail incidentId="i1" />);
  expect(await screen.findByTestId("incident-preserved")).toHaveTextContent("seal abcdef012345");
  expect(screen.getByTestId("incident-evidence-e2")).toHaveTextContent("after the seal");
  expect(screen.queryByTestId("incident-preserve")).not.toBeInTheDocument();
  await userEvent.type(screen.getByTestId("incident-resolve-text"), "Caught, vet stitched the cut");
  await userEvent.click(screen.getByTestId("incident-resolve-submit"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalledWith("resolve", { resolution: "Caught, vet stitched the cut" }));
});

test("a barn owner reads the incident (who to call, escalations, evidence) but is offered no action the server refuses", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_owner" } });
  api.get.mockResolvedValue({ data: detail({
    escalations: [{ id: "s1", level: "manager", by_name: "Gina Groom", at: "2026-10-31T10:00:00Z" }],
    evidence: [{ id: "e1", kind: "statement", text: "Seen at the gate", recorded_by_name: "Gina Groom", recorded_at: "2026-10-31T10:05:00Z" }],
  }) });
  render(<IncidentDetail incidentId="i1" />);
  expect(await screen.findByTestId("incident-call-c1")).toHaveAttribute("href", "tel:555-0100");
  expect(screen.getByTestId("incident-evidence-e1")).toBeInTheDocument();
  expect(screen.getByText("To manager")).toBeInTheDocument();
  for (const id of ["incident-escalate-submit", "incident-escalate-level", "incident-evidence-submit", "incident-evidence-text",
    "incident-resolve-submit", "incident-preserve"]) {
    expect(screen.queryByTestId(id)).not.toBeInTheDocument();
  }
});

test("a delegated incident:resolve counts, but only alongside incident:evidence, which every editor action needs", async () => {
  api.get.mockResolvedValue({ data: detail() });
  useAuth.mockReturnValue({ user: { role: "groom", delegated_capabilities: ["incident:resolve"] } });
  const { unmount } = render(<IncidentDetail incidentId="i1" />);
  expect(await screen.findByTestId("incident-resolve-submit")).toBeInTheDocument();
  expect(screen.getByTestId("incident-preserve")).toBeInTheDocument();
  unmount();
  useAuth.mockReturnValue({ user: { role: "barn_owner", delegated_capabilities: ["incident:resolve"] } });
  render(<IncidentDetail incidentId="i1" />);
  await screen.findByTestId("incident-call-c1");
  expect(screen.queryByTestId("incident-resolve-submit")).not.toBeInTheDocument();
  expect(screen.queryByTestId("incident-preserve")).not.toBeInTheDocument();
});
