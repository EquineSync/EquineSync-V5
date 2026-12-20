// FF-04-R001: the sender's list says when a pending invitation stops working, and a withdrawn one reads "withdrawn",
// the word on its button and in its confirm, not the server's status name "revoked".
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
import { api, fmtDate } from "../lib/api";
import AddPeople from "./AddPeople";

// Deadlines relative to now, so no test date goes stale.
const DAY = 24 * 60 * 60 * 1000;
const inDays = (n) => new Date(Date.now() + n * DAY).toISOString();
const row = (id, status, over = {}) => ({ id, email: `${id}@example.com`, role: "horse_owner", status,
  created_at: inDays(-4), expires_at: inDays(3), ...over });
const show = async (rows) => {
  api.get.mockImplementation(async (url) => ({ data: url.startsWith("/editor-sources/") ? { source_version: "v1" } : rows }));
  render(<MemoryRouter><AddPeople /></MemoryRouter>);
  await screen.findByTestId(`add-people-invite-${rows[0].id}`);
};

test("a pending invitation says the day it expires", async () => {
  const expires = inDays(3);
  await show([row("p1", "pending", { expires_at: expires })]);
  expect(screen.getByTestId("add-people-expires-p1")).toHaveTextContent(`expires ${fmtDate(expires)}`);
});

// Nothing marks an unanswered invitation expired until its link is opened (routes/invites.py verify and accept), so a
// row past its deadline can still read pending. It says the link expired, and Send again (which sets a new deadline) is
// still offered.
test("a pending invitation past its deadline says it expired, not that it expires", async () => {
  const expired = inDays(-2);
  await show([row("p3", "pending", { expires_at: expired })]);
  const line = screen.getByTestId("add-people-expires-p3");
  expect(line).toHaveTextContent(`expired ${fmtDate(expired)}`);
  expect(line).not.toHaveTextContent("expires");
  expect(screen.getByTestId("add-people-resend-p3")).toBeInTheDocument();
});

test.each(["accepted", "revoked", "expired"])("a %s invitation has no expiry line", async (status) => {
  await show([row("x1", status)]);
  expect(screen.queryByTestId("add-people-expires-x1")).not.toBeInTheDocument();
});

test("a pending invitation the server sends no expiry for has no expiry line", async () => {
  await show([row("p2", "pending", { expires_at: null })]);
  expect(screen.queryByTestId("add-people-expires-p2")).not.toBeInTheDocument();
});

test("a withdrawn invitation reads withdrawn, as its button and confirm say", async () => {
  await show([row("w1", "revoked")]);
  const invite = screen.getByTestId("add-people-invite-w1");
  expect(invite).toHaveTextContent("withdrawn");
  expect(invite).not.toHaveTextContent("revoked");
});
