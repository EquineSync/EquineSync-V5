// FD-2026-10-02-44: a public signup creates its own barn or asks to join one.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
const mockRefresh = jest.fn();
let mockUser = { id: "u1", role: "horse_owner", workspace: "private" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser, refreshMe: mockRefresh }) }));
import { api } from "../lib/api";
import BarnAccess from "./BarnAccess";
import BarnJoinRequestsCard from "../components/BarnJoinRequestsCard";
import { resolvePostLoginPath } from "../lib/roleLanding";

const access = (over = {}) => ({ workspace: "private", barn: null, can_create_barn: true, can_request_to_join: true,
  facility_types: ["boarding", "training"], requests: [], ...over });

beforeEach(() => { api.post.mockReset(); api.post.mockResolvedValue({ data: {} }); api.get.mockReset(); mockRefresh.mockReset(); });

test("searching shows barn names and asking sends a request", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/barn-access" ? access() : [{ id: "b1", name: "Willow Creek", facility_type: "boarding" }] }));
  render(<MemoryRouter><BarnAccess /></MemoryRouter>);
  await userEvent.type(await screen.findByTestId("barn-access-query"), "willow");
  await userEvent.click(screen.getByTestId("barn-access-search"));
  await userEvent.click(await screen.findByTestId("barn-access-ask-b1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/barn-access/requests", { barn_id: "b1", message: null }));
});

test("creating a barn posts the name and refreshes the session", async () => {
  api.get.mockResolvedValue({ data: access({ can_request_to_join: false }) });
  render(<MemoryRouter><BarnAccess /></MemoryRouter>);
  expect(screen.queryByTestId("barn-access-join")).not.toBeInTheDocument();
  await userEvent.type(await screen.findByTestId("barn-access-name"), "Hollow Oak");
  await userEvent.click(screen.getByTestId("barn-access-create-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/barn-access/create", { name: "Hollow Oak", facility_type: "boarding" }));
  await waitFor(() => expect(mockRefresh).toHaveBeenCalled());
});

test("a pending request can be withdrawn; an invite-only account is told so", async () => {
  api.get.mockResolvedValue({ data: access({ can_create_barn: false, can_request_to_join: false,
    requests: [{ id: "r1", barn_name: "Willow Creek", status: "pending", role: "rider" }] }) });
  render(<MemoryRouter><BarnAccess /></MemoryRouter>);
  expect(await screen.findByTestId("barn-access-invite-only")).toBeInTheDocument();
  await userEvent.click(screen.getByTestId("barn-access-withdraw-r1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/barn-access/requests/r1/withdraw", {}));
});

test("management approves a request after confirming", async () => {
  api.get.mockResolvedValue({ data: { pending: [{ id: "r1", requester_name: "Olive", requester_email: "o@x.test", role: "horse_owner", created_at: "2026-10-02T10:00:00Z" }], answered: [] } });
  jest.spyOn(window, "confirm").mockReturnValue(true);
  render(<BarnJoinRequestsCard />);
  await userEvent.click(await screen.findByTestId("barn-join-approve-r1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/barn-join-requests/r1/approve", {}));
});

test("a barn owner with no barn lands on the create-or-join page; an owner on their own does not", () => {
  expect(resolvePostLoginPath({ id: "u", role: "barn_owner", workspace: "private", email_verified: true })).toBe("/barn-access");
  expect(resolvePostLoginPath({ id: "u", role: "horse_owner", workspace: "private" })).not.toBe("/barn-access");
  expect(resolvePostLoginPath({ id: "u", role: "barn_manager", workspace: "barn" })).not.toBe("/barn-access");
});
