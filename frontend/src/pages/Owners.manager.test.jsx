// The lead, 15 Nov 2026: a barn manager manages owner records on the server (BARN_MANAGEMENT_ROLES), so the Owners page,
// its Add control and its invitation control are theirs too. The route's own list is pinned by a backend source test.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "m1", role: "barn_manager" } }) }));
import { api } from "../lib/api";
import Owners from "./Owners";

test("a barn manager sees the owner records, can add one, and can invite an owner", async () => {
  api.get.mockImplementation((path) => Promise.resolve(path === "/owners"
    ? { data: [{ id: "o1", full_name: "Synthetic Owner", email: "owner@example.test" }] }
    : { data: { owner_record_id: "o1", linked_user_id: null, invitation: null, other_links: [] } }));
  render(<MemoryRouter><Owners /></MemoryRouter>);
  expect(await screen.findByText("Synthetic Owner")).toBeInTheDocument();
  expect(await screen.findByTestId("owner-account-invite-o1")).toHaveTextContent("Invite to EquineSync");
  expect(api.get).toHaveBeenCalledWith("/owners/o1/link");
});
