// Founder, 24 Dec 2026 (IDENTITY_FEATURES=guardian_first_joins): the barn's list says a minor's accept is waiting for a
// parent or guardian, and that one was declined, never who answered or why. A declined row offers nothing to do.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), message: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ status: "account", ready: true,
  preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true) }) }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "m1", role: "barn_manager", barn_id: "barn" } }) }));
import { api } from "../lib/api";
import AddPeople, { AWAITING_GUARDIAN } from "./AddPeople";

const DAY = 24 * 60 * 60 * 1000;
const inDays = (n) => new Date(Date.now() + n * DAY).toISOString();
const row = (id, status, over = {}) => ({ id, email: `${id}@example.com`, role: "rider", status,
  created_at: inDays(-1), expires_at: inDays(6), ...over });
const show = async (rows) => {
  api.get.mockImplementation(async (url) => ({ data: url.startsWith("/editor-sources/") ? { source_version: "v1" } : rows }));
  render(<MemoryRouter><AddPeople /></MemoryRouter>);
  await screen.findByTestId(`add-people-invite-${rows[0].id}`);
};

test("a pending invitation waiting for a guardian says so, and can still be sent again or withdrawn", async () => {
  await show([row("w1", "pending", { awaiting_guardian: true })]);
  const invite = screen.getByTestId("add-people-invite-w1");
  expect(screen.getByTestId("add-people-awaiting-guardian-w1")).toHaveTextContent(AWAITING_GUARDIAN);
  expect(AWAITING_GUARDIAN).toBe("awaiting guardian");
  expect(invite).not.toHaveTextContent("pending");
  expect(screen.getByTestId("add-people-resend-w1")).toBeInTheDocument();
});

test("a pending invitation not waiting reads pending, as before", async () => {
  await show([row("p1", "pending", { awaiting_guardian: false })]);
  expect(screen.getByTestId("add-people-invite-p1")).toHaveTextContent("pending");
  expect(screen.queryByTestId("add-people-awaiting-guardian-p1")).toBeNull();
});

test("a declined invitation reads declined, with nothing to send again or withdraw", async () => {
  await show([row("d1", "declined")]);
  const invite = screen.getByTestId("add-people-invite-d1");
  expect(invite).toHaveTextContent("declined");
  expect(screen.queryByTestId("add-people-resend-d1")).toBeNull();
});
