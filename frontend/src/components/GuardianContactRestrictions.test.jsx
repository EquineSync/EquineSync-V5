// FD-2026-09-20-02: the guardian's stop-contact panel records, lists and
// withdraws requests, and stays hidden for anyone who is not a guardian.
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

import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));

import { api } from "../lib/api";
import GuardianContactRestrictions from "./GuardianContactRestrictions";

const guardianData = {
  role: "guardian",
  students: [{ id: "sp-teen", full_name: "Tia", barn_id: "barn-1" }],
  adults: [{ id: "trainer-1", full_name: "Tess", role: "trainer" }],
  items: [{ id: "mcr-1", student_profile_id: "sp-teen", scope: "adult", adult_user_id: "trainer-1", status: "active", reason: "Please stop." }],
};

beforeEach(() => { api.post.mockReset(); window.confirm = () => true; });

test("a guardian sees their requests with the reason and can withdraw one", async () => {
  api.get.mockResolvedValue({ data: guardianData });
  api.post.mockResolvedValue({ data: { ...guardianData.items[0], status: "withdrawn" } });
  render(<GuardianContactRestrictions />);
  const row = await screen.findByTestId("restriction-mcr-1");
  expect(row).toHaveTextContent("Tia · no contact from Tess");
  expect(row).toHaveTextContent("Please stop.");
  await userEvent.selectOptions(screen.getByTestId("restriction-student"), "sp-teen");
  await userEvent.click(await screen.findByTestId("restriction-withdraw-mcr-1"));
  await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledWith("withdraw", { restriction_id: "mcr-1" }));
});

test("recording a barn-wide request posts organization scope without an adult", async () => {
  api.get.mockResolvedValue({ data: { ...guardianData, items: [] } });
  api.post.mockResolvedValue({ data: { id: "mcr-2" } });
  render(<GuardianContactRestrictions />);
  await userEvent.selectOptions(await screen.findByTestId("restriction-student"), "sp-teen");
  await userEvent.selectOptions(screen.getByTestId("restriction-scope"), "organization");
  await userEvent.click(screen.getByTestId("restriction-submit"));
  await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledWith("create", {
    student_profile_id: "sp-teen", scope: "organization", adult_user_id: null, reason: null,
  }));
});

test("anyone who is not a guardian sees nothing", async () => {
  api.get.mockResolvedValue({ data: { role: "admin", items: [], students: [], adults: [] } });
  const { container } = render(<GuardianContactRestrictions />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
});

test("a guardian sees which child's login they manage (founder answer 13)", async () => {
  api.get.mockResolvedValue({ data: { ...guardianData, students: [
    { id: "sp-kid", full_name: "Kit", barn_id: "barn-1", login_state: "guardian_managed" },
    { id: "sp-teen", full_name: "Tia", barn_id: "barn-1", login_state: "active" },
  ] } });
  render(<GuardianContactRestrictions />);
  expect(await screen.findByTestId("guardian-login-state-sp-kid")).toHaveTextContent("Kit: login managed by you (signing in is turned off)");
  expect(screen.queryByTestId("guardian-login-state-sp-teen")).not.toBeInTheDocument();
});
