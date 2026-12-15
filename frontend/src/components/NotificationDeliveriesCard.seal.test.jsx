// FF-29-R004 / FF-29-R011 (B30): a barn switch that another open workspace refuses leaves the page where it is.
// The card was sealed with the rest, so a read that answers afterwards shows nothing, not the rows read before the seal.
import React from "react";
import { act, render, screen } from "@testing-library/react";
import NotificationDeliveriesCard from "./NotificationDeliveriesCard";
import { activateBarnContext } from "./BarnSwitcher";
import { activeBarn, api } from "../lib/api";
import { registerRecoveryLifecycle } from "../lib/recoveryLifecycle";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({
  ...jest.requireActual("../lib/api"),
  api: { get: jest.fn() },
  activeBarn: { get: () => mockUser?.barn_id, set: jest.fn() },
}));

const event = (id) => ({
  id, event_type: "task.completed", category: "feed", title: "Feed task for Comet", occurred_at: "2026-12-09T08:50:00Z",
  recipient_count: 3, dispatch: { state: "done", at: "2026-12-09T08:50:30Z" }, in_app: { created: 3, read: 2, guardian_copies: 0, held: 0 },
  email: { states: { accepted: 1 }, held: {}, not_sent: {} },
});

beforeEach(() => {
  mockUser = { id: "manager-1", role: "barn_manager", barn_id: "barn-1" };
  api.get.mockReset();
  activeBarn.set.mockReset();
});

test("a switch refused by another workspace's recovery stays put, and the read answering afterwards shows nothing", async () => {
  let finish;
  api.get.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
  const { container } = render(<NotificationDeliveriesCard />);
  expect(api.get).toHaveBeenCalledTimes(1);
  // Another open workspace whose local draft journal can't be sealed answers false, as a failed journal does.
  const unregister = registerRecoveryLifecycle({ seal: async () => false });
  try {
    await act(async () => {
      await expect(activateBarnContext("barn-2")).rejects.toThrow("Private recovery needs attention before changing workspaces.");
    });
    // The switch stopped before choosing the other barn, so this page stays.
    expect(activeBarn.set).not.toHaveBeenCalled();
    await act(async () => { finish({ data: { events: [event("ev-old")], more: false, limit: 25, guardian_manager: true } }); });
    expect(screen.queryByTestId("delivery-event-ev-old")).toBeNull();
    expect(screen.queryByTestId("notification-deliveries-card")).toBeNull();
    expect(container).toBeEmptyDOMElement();
    expect(api.get).toHaveBeenCalledTimes(1);
  } finally {
    unregister();
  }
});
