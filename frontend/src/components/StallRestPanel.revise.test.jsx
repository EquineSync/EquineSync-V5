// FF-10-R007 slice 2: whoever manages stall rest changes the order's restrictions as a new version, where the lane
// answers; where it is off the panel offers only ending the order, as before.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
let mockData;
let mockReads = 0;
const mockRead = () => { mockReads += 1; return Promise.resolve({ data: mockData }); };   // stable; survives resetMocks
jest.mock("../hooks/useCareEditor", () => () => ({
  read: mockRead, execute: jest.fn(), disabled: false, busy: false, pending: false, locked: false, guardLeave: (f) => f(),
}));
jest.mock("./CareEditorStatus", () => () => null);
jest.mock("./OwnerReadsHint", () => () => null);
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), patch: jest.fn(), post: jest.fn() },
  fmtDate: () => "3 Nov", fmtDateTime: () => "3 Nov 09:00" }));
import { api } from "../lib/api";
import { toast } from "sonner";
import StallRestPanel from "./StallRestPanel";

const order = { id: "sro1", reason: "Tendon strain", started_at: "2026-11-03T08:00:00Z", started_by_name: "Ada", restrictions_version: 2,
  restrictions_updated_at: "2026-11-03T10:00:00Z",
  restrictions: { turnout: "hand_walk", hand_walk_minutes: 10, notes: "" } };

beforeEach(() => { jest.clearAllMocks(); mockData = { current: order, history: [] }; });

test("with the lane off there is no change of restrictions", async () => {
  let refused;
  api.get.mockImplementation(() => { refused = Promise.reject({ response: { status: 404 } }); return refused; });
  render(<StallRestPanel horseId="h1" canManage />);
  await screen.findByTestId("stall-rest-end");
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  await refused.catch(() => {});
  await new Promise((r) => setTimeout(r, 0));   // the refusal has settled
  expect(screen.queryByTestId("stall-rest-revise")).not.toBeInTheDocument();
  expect(screen.getByTestId("stall-rest-restrictions")).toHaveTextContent("hand walk");
  expect(screen.getByTestId("stall-rest-restrictions")).not.toHaveTextContent("version");
});

test("a delegated stall-rest manager who is not a lead still changes restrictions, without the review list", async () => {
  api.get.mockRejectedValue({ response: { status: 403 } });
  render(<StallRestPanel horseId="h1" canManage />);
  expect(await screen.findByTestId("stall-rest-revise")).toBeInTheDocument();
  expect(screen.queryByTestId("rehab-review-items")).not.toBeInTheDocument();
});

test("a change is a new version written over the version read, with its reason", async () => {
  api.get.mockResolvedValue({ data: { items: [] } });
  api.patch.mockResolvedValue({ data: { order: {} } });
  render(<StallRestPanel horseId="h1" canManage />);
  expect(await screen.findByTestId("stall-rest-restrictions")).toHaveTextContent("changed 3 Nov");
  await userEvent.click(await screen.findByTestId("stall-rest-revise"));
  await userEvent.clear(screen.getByTestId("stall-rest-revise-minutes"));
  await userEvent.type(screen.getByTestId("stall-rest-revise-minutes"), "15");
  expect(screen.getByTestId("stall-rest-revise-save")).toBeDisabled();   // a reason first
  await userEvent.type(screen.getByTestId("stall-rest-revise-reason"), "Vet recheck");
  await userEvent.click(screen.getByTestId("stall-rest-revise-save"));
  await waitFor(() => expect(api.patch).toHaveBeenCalledWith("/horses/h1/stall-rest/restrictions", {
    turnout: "hand_walk", hand_walk_minutes: 15, notes: "", reason: "Vet recheck", expected_version: 2, order_id: "sro1" }));
});

test.each([["restrictions_changed", "These restrictions changed since you read them. Reload them."],
           ["stall_rest_not_active", "This horse is not on stall rest."]])("a %s refusal closes the form and reads the order again", async (code, message) => {
  api.get.mockResolvedValue({ data: { items: [] } });
  api.patch.mockRejectedValue({ response: { status: 409, data: { detail: { code, message } } } });
  render(<StallRestPanel horseId="h1" canManage />);
  await userEvent.click(await screen.findByTestId("stall-rest-revise"));
  await userEvent.type(screen.getByTestId("stall-rest-revise-reason"), "Vet recheck");
  const reads = mockReads;
  await userEvent.click(screen.getByTestId("stall-rest-revise-save"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(message));
  await waitFor(() => expect(mockReads).toBeGreaterThan(reads));
  expect(screen.queryByTestId("stall-rest-revise-form")).not.toBeInTheDocument();
});
