// G1 WS-E (ES-FEAT-IDENTITY-012): a manager delegates a capability to a named person for a window with a reason.
import React from "react";
const mockAccessExecute = jest.fn();
const mockAccessForms = {};
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: options => {
  mockAccessForms[options.name] = options;
  return { disabled: false, locked: false, pending: null, busy: false, recovery: { status: "inactive" }, read: require("../lib/api").api.get,
    guardLeave: action => action(), execute: async (action, data) => { const result = await mockAccessExecute(action, data); if (result) await options.onSuccess?.(result.data, action); return result; }
  };
} }));
beforeEach(() => { mockAccessExecute.mockReset(); mockAccessExecute.mockResolvedValue({ data: { ok: true } }); });

import { render, screen, fireEvent, waitFor } from "@testing-library/react";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s }));
import { api } from "../lib/api";
import DelegationCard from "./DelegationCard";

test("delegates incident resolution to a groom until a date, with a reason", async () => {
  api.get.mockImplementation((url) => {
    if (url === "/delegations") return Promise.resolve({ data: { can_delegate: true, active_for_me: [], delegable_capabilities: ["incident:resolve", "training:write"], delegations: [{ id: "d1", from_name: "Ada", to_name: "Gus", capabilities: ["training:write"], starts_at: "2026-09-20", ends_at: "2026-09-27", reason: "Cover", status: "active", live: true }] } });
    if (url === "/staff-portal/staff-directory") return Promise.resolve({ data: [{ id: "g1", full_name: "Gus Groom", role: "groom" }] });
    return Promise.resolve({ data: [] });
  });
  api.post.mockResolvedValue({ data: {} });
  render(<DelegationCard />);
  expect(await screen.findByTestId("delegation-d1")).toHaveTextContent("Ada → Gus: training write");
  fireEvent.change(screen.getByTestId("delegation-to"), { target: { value: "g1" } });
  fireEvent.click(screen.getByTestId("delegation-cap-incident:resolve"));
  fireEvent.change(screen.getByTestId("delegation-until"), { target: { value: "2026-10-01T18:00" } });
  fireEvent.change(screen.getByTestId("delegation-reason"), { target: { value: "Show weekend" } });
  fireEvent.click(screen.getByTestId("delegation-submit"));
  await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledWith("grant", expect.objectContaining({ to_user_id: "g1", capabilities: ["incident:resolve"], reason: "Show weekend" })));
  expect(mockAccessExecute.mock.calls[0][1].ends_at).toMatch(/^2026-10-0/);
});

test("a groom sees what was delegated to them and no form", async () => {
  api.get.mockImplementation((url) => url === "/delegations" ? Promise.resolve({ data: { can_delegate: false, active_for_me: ["incident:resolve"], delegable_capabilities: [], delegations: [] } }) : Promise.resolve({ data: [] }));
  render(<DelegationCard />);
  expect(await screen.findByTestId("delegation-active-for-me")).toHaveTextContent("incident resolve");
  expect(screen.queryByTestId("delegation-form")).not.toBeInTheDocument();
});
