// FD-2026-09-28-38 item 3, Phase A: the owner approves a provider's request choosing horses.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
import { api } from "../lib/api";
import OwnerClientRequestsCard from "./OwnerClientRequestsCard";

const req = { id: "pcr_1", provider_name: "Dr. Vet", provider_category: "vet", status: "pending", message: "I saw Bella last spring.",
  created_at: "2026-09-29T08:00:00Z", expires_at: "2026-10-13T08:00:00Z" };

beforeEach(() => {
  api.get.mockResolvedValue({ data: { requests: [req], horses: [{ id: "h1", name: "Bella" }, { id: "h2", name: "Comet" }] } });
  api.post.mockReset();
  api.post.mockResolvedValue({ data: { status: "approved" } });
});

test("the owner unticks a horse and approves; only the chosen horses are sent", async () => {
  render(<OwnerClientRequestsCard />);
  expect(await screen.findByTestId("client-request-pcr_1")).toHaveTextContent("Dr. Vet · veterinarian");
  expect(screen.getByTestId("client-request-message-pcr_1")).toHaveTextContent("I saw Bella last spring.");
  await userEvent.click(screen.getByTestId("client-request-horse-pcr_1-h2"));
  await userEvent.click(screen.getByTestId("client-request-approve-pcr_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/me/client-requests/pcr_1/approve",
    { horse_ids: ["h1"], operation_id: expect.stringMatching(/^[A-Za-z0-9_-]{8,80}$/) }));
});

test("a retry after an unknown outcome reuses the operation id; a definite answer starts a new one", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 503, data: { detail: "We could not confirm this decision." } } });
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "This request changed." } } });
  render(<OwnerClientRequestsCard />);
  const approve = await screen.findByTestId("client-request-approve-pcr_1");
  await userEvent.click(approve);
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  await userEvent.click(approve);
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  await userEvent.click(approve);
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
  const ids = api.post.mock.calls.map((call) => call[1].operation_id);
  expect(ids[1]).toBe(ids[0]);
  expect(ids[2]).not.toBe(ids[1]);
});

test("decline posts without horses", async () => {
  render(<OwnerClientRequestsCard />);
  await userEvent.click(await screen.findByTestId("client-request-decline-pcr_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/me/client-requests/pcr_1/decline",
    { operation_id: expect.stringMatching(/^[A-Za-z0-9_-]{8,80}$/) }));
});

test("nothing renders when there is no pending request", async () => {
  api.get.mockResolvedValue({ data: { requests: [{ ...req, status: "approved" }], horses: [] } });
  const { container } = render(<OwnerClientRequestsCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container.querySelector("[data-testid=owner-client-requests-card]")).toBeNull();
});
