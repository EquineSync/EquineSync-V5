// FF-10-R007 slice 3: Today carries the barn's document review queue; a reader the server refuses sees nothing of it.
import React from "react";
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "worker", role: "groom", barn_id: "barn" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() }, activeBarn: { get: () => "barn" } }));
jest.mock("../lib/taskSync", () => ({ enqueueComplete: jest.fn(), enqueueSkip: jest.fn(), enqueueBulkComplete: jest.fn(), getPendingForTask: () => [], subscribeSyncState: (fn) => { fn([]); return () => {}; } }));
jest.mock("../components/CareWatch", () => ({ __esModule: true, default: () => null, restrictionText: () => "" }));
jest.mock("../components/PendingWrites", () => () => null);
jest.mock("../components/SyncConflictsCard", () => () => null);
jest.mock("../components/ScheduleConflictsCard", () => () => null);
jest.mock("../components/RehabReviewItems", () => () => null);
jest.mock("../components/OperationalResources", () => () => null);
jest.mock("../components/today/SyncBadges", () => ({ SyncHeaderBadge: () => null, SyncDot: () => null }));
jest.mock("../components/today/LastSyncedBadge", () => () => null);
jest.mock("sonner", () => ({ toast: Object.assign(jest.fn(), { success: jest.fn(), error: jest.fn() }) }));
import { api } from "../lib/api";
import Today from "./Today";

test("the queue's documents show on Today", async () => {
  api.get.mockImplementation((path) => path === "/tasks/today" ? Promise.resolve({ data: { groups: {}, counts: {} } })
    : path === "/horses" ? Promise.resolve({ data: [] })
    : path === "/documents/review-queue" ? Promise.resolve({ data: { count: 1, truncated: false, items: [{ id: "d1", horse_id: "h1", title: "Coggins", issued_at: "2026-10-01", expires_at: "2027-10-01" }] } })
    : Promise.reject({ response: { status: 404 } }));
  await act(async () => { render(<MemoryRouter><Today /></MemoryRouter>); });
  expect(await screen.findByTestId("document-review-d1")).toHaveTextContent("Coggins");
});
