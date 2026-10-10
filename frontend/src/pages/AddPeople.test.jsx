// FD-2026-10-05-48: add people at any time, by management or a trainer.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
let mockUser = { id: "t1", role: "trainer" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
import { api } from "../lib/api";
import AddPeople, { rolesFor } from "./AddPeople";

beforeEach(() => {
  api.post.mockReset(); api.post.mockResolvedValue({ data: {} });
  api.get.mockReset(); api.get.mockResolvedValue({ data: [] });
});

test("a trainer is offered client roles only; management is offered staff too", () => {
  expect(rolesFor("trainer").map((r) => r.v)).toEqual(["horse_owner", "parent", "rider"]);
  expect(rolesFor("barn_manager").map((r) => r.v)).toEqual(expect.arrayContaining(["horse_owner", "rider", "groom", "trainer"]));
  // The facility owner is management (10 Oct 2026): the same list as a manager.
  expect(rolesFor("barn_owner").map((r) => r.v)).toEqual(rolesFor("barn_manager").map((r) => r.v));
});

test("a trainer sends an invitation for a rider", async () => {
  mockUser = { id: "t1", role: "trainer" };
  render(<MemoryRouter><AddPeople /></MemoryRouter>);
  await userEvent.type(screen.getByTestId("add-people-name"), "Riley Rider");
  await userEvent.type(screen.getByTestId("add-people-email"), "riley@example.com");
  await userEvent.selectOptions(screen.getByTestId("add-people-role"), "rider");
  expect(screen.queryByRole("option", { name: "Groom" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByTestId("add-people-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invites", { full_name: "Riley Rider", email: "riley@example.com", role: "rider", message: null }));
});

test("a pending invitation can be sent again or withdrawn; an accepted one cannot", async () => {
  mockUser = { id: "m1", role: "barn_manager" };
  api.get.mockResolvedValue({ data: [
    { id: "i1", email: "a@example.com", role: "horse_owner", status: "pending", created_at: "2026-10-05T10:00:00Z" },
    { id: "i2", email: "b@example.com", role: "groom", status: "accepted", created_at: "2026-10-04T10:00:00Z" },
  ] });
  jest.spyOn(window, "confirm").mockReturnValue(true);
  render(<MemoryRouter><AddPeople /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("add-people-resend-i1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invites/i1/resend", {}));
  await userEvent.click(screen.getByTestId("add-people-revoke-i1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invites/i1/revoke", {}));
  expect(screen.queryByTestId("add-people-resend-i2")).not.toBeInTheDocument();
  expect(screen.getByRole("option", { name: "Groom" })).toBeInTheDocument();
});
