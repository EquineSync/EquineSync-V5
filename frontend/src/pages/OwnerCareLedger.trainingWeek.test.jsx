import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import OwnerDashboard from "../features/dashboards/OwnerDashboard";
import OwnerCareLedger from "./OwnerCareLedger";
import OwnerHorses from "./OwnerHorses";
import { api } from "../lib/api";

const mockUser = { id: "owner-a", role: "horse_owner", barn_id: "home-barn", workspace: "barn" };
const mockBarn = "selected-barn";
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({
  ...jest.requireActual("../lib/api"),
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn(), delete: jest.fn() },
  activeBarn: { get: () => mockBarn },
}));

const monday = "2026-11-23";
const weekPath = "/horses/h-1/training-week";
const shared = { id: "l1", kind: "lesson", trainer_name: "Coach Taylor", actual_recorded: true };
const work = { id: "w1", kind: "program_work", slot: 1, planned: "ride", state: "open" };
const week = {
  horse: { id: "h-1", name: "Juniper" }, week_of: monday, barn_timezone: "America/Chicago", truncated: false,
  days: Array.from({ length: 7 }, (_, i) => ({
    date: `2026-11-${23 + i}`, sessions: i === 0 ? [work, shared] : [], review: null,
  })),
  limits: ["Only recorded sessions appear."],
};
const ok = data => Promise.resolve({ data });
const refusal = status => Promise.reject({ response: { status, data: { detail: "Private refusal detail" } } });
const weekCalls = () => api.get.mock.calls.filter(([path]) => path === weekPath);

function serve(status = 200) {
  api.get.mockImplementation((path, config) => {
    if (path === "/owner/horses") return ok({ items: [{ id: "h-1", name: "Juniper", owned: true }] });
    if (path === "/horse-ledger/h-1/owner-summary") return ok({
      horse_id: "h-1", care_status: "all_clear", summary_cards: [], recent_owner_requests: [],
      visible_sections: { identity: { name: "Juniper", breed: "Warmblood" } }, training_summary: {},
    });
    if (path === "/barn") return ok({ id: mockBarn, timezone: "America/Chicago" });
    if (path === "/dashboard/summary") return ok({ timezone: "America/Chicago" });
    if (path === "/pulse/today") return ok({
      scope: { kind: "facility", barn_id: mockBarn, account_id: mockBarn }, generated_at: "2026-11-30T02:00:00Z",
    });
    if (path === weekPath && status === 200) {
      const requested = config?.params?.week_of;
      return requested === undefined || requested === monday ? ok(week) : refusal(422);
    }
    if (path === weekPath) return refusal(status);
    if (path === "/training/loggable-horses" || path.startsWith("/training-work/")) return refusal(403);
    return refusal(404);
  });
}

async function openFromDashboard() {
  render(<MemoryRouter initialEntries={["/dashboard/owner"]}>
    <Routes>
      <Route path="/dashboard/owner" element={<OwnerDashboard />} />
      <Route path="/my-horses" element={<OwnerHorses />} />
      <Route path="/owner/horses/:horseId" element={<OwnerCareLedger />} />
    </Routes>
  </MemoryRouter>);
  fireEvent.click(screen.getByRole("link", { name: "View my horses" }));
  fireEvent.click(await screen.findByRole("link", { name: "Juniper" }));
  await screen.findByTestId("owner-care-ledger");
}

beforeEach(() => {
  jest.resetAllMocks();
});

test("R002 the ordinary owner reaches the recorded week from My Horses without work authority", async () => {
  serve();
  await openFromDashboard();
  expect(await screen.findByRole("heading", { name: "Training week" })).toBeVisible();
  expect(screen.getByText(`Week of ${monday} · America/Chicago`)).toBeVisible();
  expect(screen.getByText(/Coach Taylor/)).toBeVisible();
  expect(screen.getByText(/Planned ride · slot 1/)).toBeVisible();
  expect(weekCalls()[0][1]).toEqual(expect.objectContaining({ _expectedUser: mockUser.id, _expectedBarn: mockBarn }));
  expect(api.get.mock.calls.map(([path]) => path).filter(path =>
    path === "/training/loggable-horses" || path.startsWith("/training-work/"))).toEqual([]);
  expect(screen.queryByRole("button", { name: /View work record|Record exception|Edit linked goals|Correct record/i })).not.toBeInTheDocument();
  for (const method of [api.post, api.put, api.patch, api.delete]) expect(method).not.toHaveBeenCalled();
});

test.each([403, 404])("R002 an owner week refusal or switched-off answer (%i) offers no week entry", async status => {
  serve(status);
  await openFromDashboard();
  await waitFor(() => expect(weekCalls()).toHaveLength(1));
  expect(screen.queryByRole("heading", { name: "Training week" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /previous week|next week|view work record/i })).not.toBeInTheDocument();
  expect(screen.queryByText(/Private refusal detail|No sessions recorded/)).not.toBeInTheDocument();
  expect(screen.getByTestId("owner-care-ledger")).toBeVisible();
});
