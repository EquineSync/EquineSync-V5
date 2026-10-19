import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Waitlist from "./Waitlist";
import { api } from "../lib/api";

let mockUser, mockOptions, mockRetained;
const mockUpdate = jest.fn(), mockComplete = jest.fn(), mockDiscard = jest.fn();
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => "barn-1" }, fmtDate: value => value || "—" }));
jest.mock("../lib/writeQueue", () => ({ enqueue: jest.fn() }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
// The existing private recovery callback seam is injected. This asserts the
// actual Waitlist/QuickAdd handoff, not encrypted storage/device durability.
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: options => {
  mockOptions = options;
  return { status: "ready", ready: true, update: mockUpdate, preserve: jest.fn(), complete: mockComplete, discard: mockDiscard, guardLocalLeave: action => action() };
} }));
const view = () => <MemoryRouter><Waitlist /></MemoryRouter>;
beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "author", role: "trainer", barn_id: "barn-1" };
  mockRetained = null;
  mockUpdate.mockImplementation(async value => { mockRetained = value; return true; });
  api.get.mockResolvedValue({ data: { records: [] } });
});

test("role loss hides the actual QuickAdd and leaves its raw private handoff intact", async () => {
  const rendered = render(view());
  await screen.findByText("No prospects waiting");
  fireEvent.click(screen.getByTestId("waitlist-add"));
  fireEvent.change(screen.getByLabelText("Client"), { target: { value: "Interrupted private inquiry" } });
  expect(mockRetained.form.client_name).toBe("Interrupted private inquiry");
  mockUser = { ...mockUser, role: "working_student" };
  await act(async () => rendered.rerender(view()));
  expect(screen.queryByLabelText("Client")).not.toBeInTheDocument();
  expect(mockComplete).not.toHaveBeenCalled(); expect(mockDiscard).not.toHaveBeenCalled();
  expect(api.post).not.toHaveBeenCalled();
  expect(mockRetained.form.client_name).toBe("Interrupted private inquiry");
  mockUser = { ...mockUser, role: "trainer" };
  await act(async () => rendered.rerender(view()));
  fireEvent.click(screen.getByTestId("waitlist-add"));
  await act(async () => mockOptions.onRestore(mockRetained));
  expect(screen.getByLabelText("Client")).toHaveValue("Interrupted private inquiry");
  expect(api.post).not.toHaveBeenCalled();
});
