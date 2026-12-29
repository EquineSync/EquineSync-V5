// FF-39-R001 (Q33): Today carries "Continue Where You Left Off", the reader's own open drafts from Private Drafts' list.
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

const reads = (drafts) => (path, config) => path === "/tasks/today" ? Promise.resolve({ data: { groups: {}, counts: {} } })
  : path === "/horses" ? Promise.resolve({ data: [] })
  : path === "/recovery-drafts/catalogue" && config?.params?.state === "active" ? drafts()
  : Promise.reject({ response: { status: 404 } });

test("a groom's open draft shows on Today, linking back to its form", async () => {
  api.get.mockImplementation(reads(() => Promise.resolve({ data: { items: [
    { draft_id: "move", adapter: "care_editor_horse_move", state: "active", revision: 1, updated_at: "2026-12-27T08:00:00Z" },
  ], next_after: null } })));
  await act(async () => { render(<MemoryRouter><Today /></MemoryRouter>); });
  expect(await screen.findByRole("heading", { name: "Continue Where You Left Off" })).toBeInTheDocument();
  expect(screen.getByTestId("continue-draft-move")).toHaveAttribute("href", "/horse-moves");
});

test("with no open drafts Today shows no such list, and the rest of the page is unchanged", async () => {
  api.get.mockImplementation(reads(() => Promise.resolve({ data: { items: [], next_after: null } })));
  await act(async () => { render(<MemoryRouter><Today /></MemoryRouter>); });
  expect(screen.getByTestId("today-page")).toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Continue Where You Left Off" })).toBeNull();
  expect(screen.queryByTestId("continue-drafts-boundary-read-failed")).toBeNull();
});
