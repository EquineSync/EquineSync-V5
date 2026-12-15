jest.mock("../hooks/useCareRead",()=>({__esModule:true,default:()=>require("../lib/api").api.get}));
// G1 WS-E: missed care is acknowledged with a reason and an action; stall-rest restrictions are on Today.
import React from "react";
const mockCareExecute = jest.fn();
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: options => ({
  disabled: false, locked: false, pending: null, busy: false, recovery: { status: "inactive" }, requestConfig: {}, capture: () => () => true,
  guardLeave: action => action(), execute: async (action, data) => { const result = await mockCareExecute(action, data); if (result) await options.onSuccess?.(result.data, action); return result; }
}) }));
beforeEach(() => { mockCareExecute.mockReset(); mockCareExecute.mockResolvedValue({ data: { ok: true } }); });

import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s, fmtTime: () => "" }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import CareWatch, { restrictionText } from "./CareWatch";

function mockLoads() {
  api.get.mockImplementation((url) => {
    if (url === "/care/missed") return Promise.resolve({ data: { misses: [{ id: "m1", task_title: "Bute for Comet", horse_names: ["Comet"], scheduled_at: "2026-09-23", missed_at: "2026-09-23" }] } });
    if (url === "/care/stall-rest") return Promise.resolve({ data: { orders: [{ id: "o1", horse_id: "h1", horse_name: "Comet", reason: "Suspensory", review_date: "2026-10-07", restrictions: { turnout: "hand_walk", hand_walk_minutes: 10, notes: "cold hose" } }] } });
    return Promise.resolve({ data: {} });
  });
}

test("a manager acknowledges a miss with reason and action; stall-rest restrictions are shown", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  mockLoads();
  api.post.mockResolvedValue({ data: {} });
  render(<CareWatch />);
  expect(await screen.findByTestId("care-stall-rest-h1")).toHaveTextContent("hand walk 10 min/day · cold hose");
  await userEvent.click(screen.getByTestId("care-miss-ack-m1"));
  expect(screen.getByTestId("care-miss-confirm-m1")).toBeDisabled();
  expect(screen.getByTestId("owner-reads-hint")).toHaveTextContent("The horse's owner can read this.");
  await userEvent.type(screen.getByTestId("care-miss-reason-m1"), "Short-staffed");
  await userEvent.type(screen.getByTestId("care-miss-action-m1"), "Given at 21:00");
  await userEvent.click(screen.getByTestId("care-miss-confirm-m1"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalledWith("acknowledge", { reason: "Short-staffed", action_taken: "Given at 21:00" }));
});

test("a groom sees the miss but has no acknowledge control", async () => {
  useAuth.mockReturnValue({ user: { role: "groom" } });
  mockLoads();
  render(<CareWatch />);
  expect(await screen.findByTestId("care-miss-m1")).toHaveTextContent("Bute for Comet · Comet");
  expect(screen.queryByTestId("care-miss-ack-m1")).not.toBeInTheDocument();
  expect(restrictionText({ turnout: "none" })).toBe("no turnout");
});

test("a barn owner acknowledges missed care (C75); a groom given the capability by delegation does too", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_owner" } });
  mockLoads();
  const { unmount } = render(<CareWatch />);
  expect(await screen.findByTestId("care-miss-ack-m1")).toBeInTheDocument();
  unmount();
  useAuth.mockReturnValue({ user: { role: "groom", delegated_capabilities: ["care:acknowledge_miss"] } });
  render(<CareWatch />);
  expect(await screen.findByTestId("care-miss-ack-m1")).toBeInTheDocument();
});

// FF-29-R005 section 2 (the lead, #1701 comment 7667143793): Today's manager pulse reads again once a miss is
// acknowledged here, so it is told; a refused acknowledgment tells it nothing.
test("an acknowledgment that is kept tells Today, and one that isn't tells it nothing", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  mockLoads();
  const onAcknowledged = jest.fn();
  mockCareExecute.mockResolvedValueOnce(null);
  render(<CareWatch onAcknowledged={onAcknowledged} />);
  await userEvent.click(await screen.findByTestId("care-miss-ack-m1"));
  await userEvent.type(screen.getByTestId("care-miss-reason-m1"), "Short-staffed");
  await userEvent.type(screen.getByTestId("care-miss-action-m1"), "Given at 21:00");
  await userEvent.click(screen.getByTestId("care-miss-confirm-m1"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalledTimes(1));
  expect(onAcknowledged).not.toHaveBeenCalled();
  await userEvent.click(screen.getByTestId("care-miss-confirm-m1"));
  await waitFor(() => expect(onAcknowledged).toHaveBeenCalledTimes(1));
});
