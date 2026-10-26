import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import HandoffReports from "./HandoffReports";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../components/QuickAddSheet", () => () => null);
jest.mock("../components/OperationalProofPanel", () => () => null);
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "mgr1", role: "barn_manager", barn_id: "b" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), patch: jest.fn(), delete: jest.fn() } }));

test("the outgoing author is not offered Review on their own handoff", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.includes("staff-directory") ? { items: [] } : { records: [
    { id: "mine", data: { shift_date: "2026-10-25", summary: "Mine", status: "submitted", outgoing_staff_user_id: "mgr1" } },
    { id: "theirs", data: { shift_date: "2026-10-25", summary: "Theirs", status: "submitted", outgoing_staff_user_id: "mgr2" } },
  ] } }));
  render(<MemoryRouter><HandoffReports /></MemoryRouter>);
  expect(await screen.findByTestId("handoff-own-mine")).toHaveTextContent("Someone else reviews your handoff");
  expect(screen.getAllByText("Review")).toHaveLength(1);
});
