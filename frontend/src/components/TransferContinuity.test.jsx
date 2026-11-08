import React from "react";
import { MemoryRouter } from "react-router-dom";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import TransferContinuity from "./TransferContinuity";
import HorseTransfers from "../pages/HorseTransfers";
import { api } from "../lib/api";

jest.mock("../hooks/useRegisteredEditor", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "nina", role: "horse_owner", barn_id: "barn-b" } }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: () => "" }));

const held = (overrides = {}) => ({
  id: "htr_1", horse_id: "h-1", status: "accepted",
  continuity: {
    state: "held", version: 4, hold_reasons: ["reconciliation_pending"],
    critical_items: [{ id: "injury:inj-1", kind: "injury", label: "RF heel" },
      { id: "medication:med-1", kind: "medication", label: "Bute 1 g" }],
    stages: {
      proposal: { state: "recorded" }, acceptance: { state: "recorded" },
      physical_movement: { state: "completed", move_id: "hmv_1" },
      responsibility_access: { state: "recorded", successor_access: "membership_granted" },
      reconciliation: { state: "open" },
    },
    can_start_move: false, can_reconcile: true, can_retry_successor_access: false,
    ...overrides,
  },
});

beforeEach(() => {
  api.get.mockReset(); api.post.mockReset();
  window.sessionStorage.clear();
});

test("handover is recorded only after every critical item is confirmed", async () => {
  const changed = jest.fn();
  api.post.mockResolvedValue({ data: {} });
  render(<TransferContinuity transfer={held()} onChanged={changed} />);
  const submit = screen.getByTestId("transfer-reconcile-submit-htr_1");
  fireEvent.click(screen.getByTestId("transfer-item-injury:inj-1"));
  expect(submit).toBeDisabled();
  fireEvent.click(screen.getByTestId("transfer-item-medication:med-1"));
  expect(submit).not.toBeDisabled();
  fireEvent.click(submit);
  await waitFor(() => expect(changed).toHaveBeenCalled());
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe("/horse-transfers/htr_1/reconcile");
  expect(body.continuity_version).toBe(4);
  expect(body.acknowledged_item_ids.sort()).toEqual(["injury:inj-1", "medication:med-1"]);
  expect(body.request_id).toMatch(/^[A-Za-z0-9_-]{6,128}$/);
});

test("a pending move is started from the transfer and the case says why it is open", async () => {
  const changed = jest.fn();
  api.post.mockResolvedValue({ data: {} });
  const transfer = held({ can_reconcile: false, can_start_move: true, hold_reasons: ["physical_movement_pending"] });
  transfer.continuity.stages.physical_movement = { state: "pending", last_move_outcome: "declined" };
  render(<TransferContinuity transfer={transfer} onChanged={changed} />);
  expect(screen.getByText(/stays open until the horse has moved/)).toBeInTheDocument();
  expect(screen.getByText(/last move was declined/)).toBeInTheDocument();
  expect(screen.queryByTestId("transfer-reconcile-htr_1")).not.toBeInTheDocument();
  fireEvent.click(screen.getByTestId("transfer-start-move-htr_1"));
  expect(api.post).toHaveBeenCalledWith("/horse-transfers/htr_1/start-move", {});
  await waitFor(() => expect(changed).toHaveBeenCalled());
  expect(screen.getByTestId("transfer-start-move-htr_1")).not.toBeDisabled();
});

test("staged acceptance reviews first and retries with the same attempt id", async () => {
  const pending = { id: "htr_2", horse_id: "h-2", status: "pending_acceptance", to_owner_user_id: "nina" };
  api.get.mockImplementation((url) => {
    if (url === "/horse-transfers/pending") return Promise.resolve({ data: { items: [pending] } });
    if (url === "/horse-transfers/capabilities") return Promise.resolve({ data: { staged_continuity: { available: true } } });
    if (url === "/horse-transfers/htr_2/continuity-preview") {
      return Promise.resolve({ data: { review_version: "v".repeat(64), physical_movement_required: true,
        critical_items: [{ id: "medication:med-1", kind: "medication" }] } });
    }
    return Promise.reject(new Error(url));
  });
  api.post.mockRejectedValueOnce(new Error("network")).mockResolvedValueOnce({ data: {} });
  render(<MemoryRouter initialEntries={["/horse-transfers"]}><HorseTransfers /></MemoryRouter>);
  await screen.findByTestId("horse-transfer-card-htr_2");
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/horse-transfers/capabilities"));
  fireEvent.click(screen.getByTestId("horse-transfer-accept-htr_2"));
  await screen.findByTestId("transfer-accept-review");
  expect(screen.getByText(/stays at its current barn until a move/)).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("transfer-accept-confirm"));
  await screen.findByText(/Acceptance is not confirmed/);
  fireEvent.click(screen.getByTestId("transfer-accept-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  const [first, second] = api.post.mock.calls.map(([, body]) => body);
  expect(first.review_version).toBe("v".repeat(64));
  expect(second.request_id).toBe(first.request_id);
});
