// G1 WS-E (HLF-114): a manager restricts a guardian's lesson authority with a reason and an order reference.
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
import GuardianAuthorityPanel from "./GuardianAuthorityPanel";

test("restricts the LESSON_PARTICIPATION scope with a reason and reference", async () => {
  api.get.mockImplementation((url) => {
    if (url === "/student-profiles") return Promise.resolve({ data: [{ id: "s1", full_name: "Tina Teen" }] });
    if (url === "/student-profiles/s1/guardian-links") return Promise.resolve({ data: { authority_scopes: ["COMMUNICATION", "LESSON_PARTICIPATION"], links: [{ id: "l1", status: "active", guardian_name: "Pat Parent", relationship: "parent", is_primary: true, restricted_scopes: [], disputed: false }] } });
    return Promise.resolve({ data: [] });
  });
  api.post.mockResolvedValue({ data: {} });
  render(<GuardianAuthorityPanel />);
  fireEvent.change(await screen.findByTestId("guardian-authority-student"), { target: { value: "s1" } });
  expect(await screen.findByTestId("guardian-link-l1")).toHaveTextContent("Full authority");
  fireEvent.click(screen.getByTestId("guardian-link-restrict-l1"));
  expect(screen.getByTestId("guardian-link-restrict-confirm-l1")).toBeDisabled();
  fireEvent.click(screen.getByTestId("guardian-scope-LESSON_PARTICIPATION"));
  fireEvent.change(screen.getByTestId("guardian-link-reason-l1"), { target: { value: "Court order limits lesson decisions" } });
  fireEvent.change(screen.getByTestId("guardian-link-evidence-l1"), { target: { value: "FC-2026-0912" } });
  fireEvent.click(screen.getByTestId("guardian-link-restrict-confirm-l1"));
  await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledWith("restrict", { link_id: "l1", restricted_scopes: ["LESSON_PARTICIPATION"], disputed: false, reason: "Court order limits lesson decisions", evidence_reference: "FC-2026-0912" }));
});

test("the barn sees when a guardian manages the child's login (founder answer 13)", async () => {
  api.get.mockImplementation((url) => {
    if (url === "/student-profiles") return Promise.resolve({ data: [{ id: "s1", full_name: "Kit Kid" }] });
    if (url === "/student-profiles/s1/guardian-links") return Promise.resolve({ data: { authority_scopes: [], links: [], login_state: "guardian_managed" } });
    return Promise.resolve({ data: [] });
  });
  render(<GuardianAuthorityPanel />);
  fireEvent.change(await screen.findByTestId("guardian-authority-student"), { target: { value: "s1" } });
  expect(await screen.findByTestId("guardian-authority-login-state")).toHaveTextContent("Login: managed by their guardian (signing in is turned off)");
});

test("no line when the child's login is their own or there is none", async () => {
  api.get.mockImplementation((url) => {
    if (url === "/student-profiles") return Promise.resolve({ data: [{ id: "s1", full_name: "Tina Teen" }] });
    if (url === "/student-profiles/s1/guardian-links") return Promise.resolve({ data: { authority_scopes: [], links: [], login_state: "active" } });
    return Promise.resolve({ data: [] });
  });
  render(<GuardianAuthorityPanel />);
  fireEvent.change(await screen.findByTestId("guardian-authority-student"), { target: { value: "s1" } });
  await screen.findByText("No guardian relationships on file.");
  expect(screen.queryByTestId("guardian-authority-login-state")).not.toBeInTheDocument();
});
