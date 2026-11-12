// C72: the turnout requests waiting on this person, and their own waiting.
import React from "react";
import { MemoryRouter } from "react-router-dom";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), put: jest.fn(), post: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
import { api } from "../lib/api";
import TurnoutRequests from "./TurnoutRequests";

const row = (extra) => ({ id: "tcr_1", horse_id: "h1", horse_name: "Ace", field: "turnout_group", field_label: "Turnout group",
  value: "Mares", base: "Geldings", state: "pending", version: 1, requested_by_name: "Tess", reason: null,
  can_decide: true, can_withdraw: false, ...extra });
const show = () => render(<MemoryRouter><TurnoutRequests /></MemoryRouter>);

beforeEach(() => { jest.resetAllMocks(); });

test("says so when turnout requests are switched off", async () => {
  api.get.mockResolvedValue({ data: { turnout_requests: false } });
  show();
  expect(await screen.findByTestId("turnout-requests-off")).toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalledWith("/trainer-authority/turnout-requests");
});

test("lists what waits on the person, with the horse, and approving reloads the list", async () => {
  let box = { to_decide: [row()], mine: [row({ id: "tcr_2", horse_name: "Bo", can_decide: false, can_withdraw: true })], truncated: false };
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { turnout_requests: true } : box }));
  api.post.mockImplementation(() => { box = { to_decide: [], mine: box.mine, truncated: false }; return Promise.resolve({ data: {} }); });
  show();
  const waiting = await screen.findByTestId("turnout-requests-to-decide");
  expect(waiting).toHaveTextContent("Ace · Turnout group: Geldings → Mares");
  expect(screen.getByTestId("turnout-requests-mine")).toHaveTextContent("Bo");
  fireEvent.click(screen.getByTestId("turnout-request-approve-tcr_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/trainer-authority/turnout-requests/tcr_1/decide",
    { decision: "approve", version: 1 }));
  expect(await screen.findByText("Nothing is waiting on you.")).toBeInTheDocument();
});

test("a long barn-wide list says only the oldest were checked", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { turnout_requests: true }
    : { to_decide: [], mine: [], truncated: true } }));
  show();
  expect(await screen.findByTestId("turnout-requests-truncated")).toHaveTextContent("only the oldest were checked");
});

test("a failed read says so and offers a retry", async () => {
  api.get.mockRejectedValue(new Error("offline"));
  show();
  expect(await screen.findByTestId("turnout-requests-failed")).toBeInTheDocument();
});
