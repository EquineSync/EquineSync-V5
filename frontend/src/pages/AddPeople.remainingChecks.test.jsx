// FF-04-R001 (IDENTITY_FEATURES=invite_checks): a pending invitation says what it still needs before the invitee joins,
// from the remaining_checks GET /invites serves. A row the server names none for (the switch off, or nothing left)
// reads as before, and so does a row that isn't pending.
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
import AddPeople from "./AddPeople";

const DAY = 24 * 60 * 60 * 1000;
const inDays = (n) => new Date(Date.now() + n * DAY).toISOString();
const row = (id, status, over = {}) => ({ id, email: `${id}@example.com`, role: "rider", status,
  created_at: inDays(-1), expires_at: inDays(6), ...over });
const show = async (rows) => {
  api.get.mockImplementation(async (url) => ({ data: url.startsWith("/editor-sources/") ? { source_version: "v1" } : rows }));
  render(<MemoryRouter><AddPeople /></MemoryRouter>);
  await screen.findByTestId(`add-people-invite-${rows[0].id}`);
};
const line = (id) => screen.queryByTestId(`add-people-remaining-${id}`);

// The words as approved in the product answer of 29 Dec 2026 (8175279150, card 3), joined with ", " and a final " and ".
test("each check reads by its name, in the order the server gives", async () => {
  await show([row("p1", "pending", { remaining_checks: ["terms", "guardian", "expired"] })]);
  expect(line("p1")).toHaveTextContent(
    "Still needed: their agreement to the Terms of Service and Privacy Policy, a parent or guardian's agreement and a "
    + "new link (use Send Again).");
});

test.each([
  [["terms"], "Still needed: their agreement to the Terms of Service and Privacy Policy."],
  [["guardian"], "Still needed: a parent or guardian's agreement."],
  [["expired"], "Still needed: a new link (use Send Again)."],
  [["terms", "expired"], "Still needed: their agreement to the Terms of Service and Privacy Policy and a new link (use Send Again)."],
])("the checks %p read as words", async (checks, words) => {
  await show([row("p2", "pending", { remaining_checks: checks })]);
  expect(line("p2")).toHaveTextContent(words);
});

test("nothing left, or no field at all, says nothing more", async () => {
  await show([row("none", "pending", { remaining_checks: [] }), row("old", "pending")]);
  expect(line("none")).toBeNull();
  expect(line("old")).toBeNull();
});

test("a check the page doesn't know is left out, and a row that isn't pending says nothing", async () => {
  await show([row("p3", "pending", { remaining_checks: ["terms", "something_new"] }),
    row("a1", "accepted", { remaining_checks: ["terms"] })]);
  expect(line("p3")).toHaveTextContent("Still needed: their agreement to the Terms of Service and Privacy Policy.");
  expect(line("p3")).not.toHaveTextContent("something_new");
  expect(line("a1")).toBeNull();
});

test("a date of birth is never named, even if a server sends it", async () => {
  await show([row("p4", "pending", { remaining_checks: ["birthdate", "terms"] }),
    row("p5", "pending", { remaining_checks: ["birthdate"] })]);
  expect(line("p4")).toHaveTextContent("Still needed: their agreement to the Terms of Service and Privacy Policy.");
  expect(line("p4")).not.toHaveTextContent("date of birth");
  expect(line("p5")).toBeNull();
});
