import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { HorseStaysList, HorseStayDetail, ArrivalEntryLink, itemChanges } from "./HorseStays";
import { sealRecovery } from "../lib/recoveryLifecycle";
import { withArrivals, ARRIVALS_ITEM } from "../components/Sidebar";
import { api } from "../lib/api";
import { resetArrivalsAvailable } from "../lib/arrivalsCapability";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "groom-1", role: "groom", barn_id: "barn-b" } }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (v) => String(v) }));

const item = (key, extra = {}) => ({
  key, stage: "pre_arrival", title: `Item ${key}`, responsible_role: "management", status: "open", rev: 0,
  reason: null, note: null, link: null, suggested_date: null, flags: [], can_update: true,
  allowed_statuses: ["done", "needs_info", "not_applicable"], can_move_date: false, corrections: 0, ...extra,
});

const stay = (extra = {}) => ({
  id: "hst_1", kind: "arrival", horse_id: "h-1", horse_name: "Bella", barn_id: "barn-b", status: "open", version: 3,
  my_roles: ["care_staff"], arrival: null, can_record_arrival: true, can_close: false,
  readiness: { settled: 1, total: 3, open: ["contacts"], needs_info: [], meaning: "Readiness only." },
  stages: [{ stage: "pre_arrival", items: [item("contacts")] }, { stage: "arrival", items: [] },
    { stage: "days_1_5", items: [item("day_1", { stage: "days_1_5", flags: ["waits_for_arrival"], can_update: false, allowed_statuses: [] })] }],
  ...extra,
});

function Where() {
  const location = useLocation();
  return <div data-testid="where">{location.pathname}{location.search}</div>;
}

const renderAt = (entry) => render(
  <MemoryRouter initialEntries={[entry]}>
    <Routes>
      <Route path="/horse-stays" element={<><HorseStaysList /><Where /></>} />
      <Route path="/horse-stays/:stayId" element={<><HorseStayDetail /><Where /></>} />
      <Route path="/horses/:id" element={<><ArrivalEntryLink horseId="h-1" /><Where /></>} />
    </Routes>
  </MemoryRouter>,
);

beforeEach(() => {
  api.get.mockReset(); api.post.mockReset(); resetArrivalsAvailable();
  window.localStorage.clear(); window.sessionStorage.clear();
});

test("filters live in the address and Back from a case returns to them", async () => {
  api.get.mockImplementation((url) => (url === "/horse-stays"
    ? Promise.resolve({ data: { items: [stay()] } })
    : Promise.resolve({ data: stay() })));
  renderAt("/horse-stays");
  fireEvent.click(await screen.findByTestId("horse-stays-filter-arrival-closed"));
  await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/horse-stays?kind=arrival&status=closed"));
  expect(api.get).toHaveBeenLastCalledWith("/horse-stays", { params: { kind: "arrival", status: "closed" } });
  fireEvent.click(await screen.findByTestId("horse-stay-row-hst_1"));
  await screen.findByTestId("horse-stay-page");
  fireEvent.click(screen.getByTestId("horse-stay-back"));
  await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/horse-stays?kind=arrival&status=closed"));
});

test("a case this person cannot see shows a safe page with the home link and nothing else", async () => {
  api.get.mockRejectedValue({ response: { status: 404, data: { detail: "Arrival or departure not found" } } });
  renderAt("/horse-stays/hst_9");
  await screen.findByTestId("horse-stays-unavailable");
  expect(screen.getByRole("link", { name: "Arrivals and departures" })).toHaveAttribute("href", "/horse-stays");
  expect(screen.queryByText(/Bella/)).not.toBeInTheDocument();
});

test("a stale item keeps the person's entry and shows what it is now", async () => {
  api.get.mockResolvedValue({ data: stay() });
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: {
    code: "stay_item_changed", message: "Someone changed this item.", current: { status: "done", note: "Called vet" } } } } });
  renderAt("/horse-stays/hst_1");
  fireEvent.change(await screen.findByTestId("horse-stay-status-contacts"), { target: { value: "needs_info" } });
  fireEvent.click(screen.getByTestId("horse-stay-save-contacts"));
  await screen.findByTestId("horse-stay-current-contacts");
  expect(screen.getByText(/Someone changed this item/)).toBeInTheDocument();
  expect(screen.getByTestId("horse-stay-status-contacts")).toHaveValue("needs_info");
  const [, body] = api.post.mock.calls[0];
  expect(body).toEqual(expect.objectContaining({ rev: 0, status: "needs_info" }));
});

test("the arrival form is a private draft: kept through a failure and a reopen, never sent on its own", async () => {
  api.get.mockResolvedValue({ data: stay() });
  api.post.mockRejectedValueOnce(new Error("network"));
  const first = renderAt("/horse-stays/hst_1");
  fireEvent.change(await screen.findByTestId("horse-stay-arrival-at"), { target: { value: "2026-10-20T07:30" } });
  fireEvent.change(screen.getByTestId("horse-stay-arrival-location"), { target: { value: "Stall 7" } });
  fireEvent.click(screen.getByTestId("horse-stay-arrival-save"));
  await screen.findByText(/Not saved/);
  const sentId = api.post.mock.calls[0][1].request_id;
  first.unmount();
  api.post.mockClear();
  renderAt("/horse-stays/hst_1");
  expect(await screen.findByTestId("horse-stay-arrival-location")).toHaveValue("Stall 7");
  expect(api.post).not.toHaveBeenCalled();
  api.post.mockResolvedValueOnce({ data: stay({ can_record_arrival: false, arrival: {
    actual_at: "2026-10-20T14:30:00Z", local_date: "2026-10-20", location: "Stall 7", received_by_name: "Groom" } }) });
  fireEvent.click(screen.getByTestId("horse-stay-arrival-save"));
  await screen.findByTestId("horse-stay-arrival");
  expect(api.post.mock.calls[0][1].request_id).toBe(sentId);
});

test("Horse → Arrival & departure appears only where the feature is on", async () => {
  api.get.mockResolvedValueOnce({ data: { available: false } });
  const off = renderAt("/horses/h-1");
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/horse-stays/capabilities"));
  expect(screen.queryByTestId("horse-arrival-departure-link")).not.toBeInTheDocument();
  off.unmount();
  resetArrivalsAvailable();
  api.get.mockResolvedValueOnce({ data: { available: true } });
  renderAt("/horses/h-1");
  const link = await screen.findByTestId("horse-arrival-departure-link");
  expect(link).toHaveAttribute("href", "/horse-stays?horse_id=h-1");
});

test("Operations gains the entry only when the server says the feature is on", () => {
  const sections = [{ label: "Manager", items: [{ to: "/today" }] }, { label: "Operations", items: [{ to: "/billing" }] }];
  expect(withArrivals(sections, false)).toBe(sections);
  const on = withArrivals(sections, true);
  expect(on[1].items).toEqual([{ to: "/billing" }, ARRIVALS_ITEM]);
  expect(on[0].items).toEqual([{ to: "/today" }]);
  expect(withArrivals([{ label: "Facility", items: [] }], true)[0].items).toEqual([ARRIVALS_ITEM]);
});


test("an unsaved entry typed against an older version is set aside, not sent over someone's change", async () => {
  api.get.mockResolvedValue({ data: stay() });
  const first = renderAt("/horse-stays/hst_1");
  fireEvent.change(await screen.findByTestId("horse-stay-status-contacts"), { target: { value: "needs_info" } });
  first.unmount();
  // Meanwhile management marked it done.
  api.get.mockResolvedValue({ data: stay({ stages: [{ stage: "pre_arrival", items: [item("contacts", { status: "done", rev: 1 })] }] }) });
  renderAt("/horse-stays/hst_1");
  await screen.findByTestId("horse-stay-set-aside-contacts");
  expect(screen.getByTestId("horse-stay-status-contacts")).toHaveValue("done");
  expect(screen.getByTestId("horse-stay-save-contacts")).toBeDisabled();
});

test("signing out clears unsaved arrival work from this tab", async () => {
  api.get.mockResolvedValue({ data: stay() });
  const view = renderAt("/horse-stays/hst_1");
  fireEvent.change(await screen.findByTestId("horse-stay-arrival-location"), { target: { value: "Stall 7" } });
  expect(Object.keys(window.sessionStorage).some((k) => k.startsWith("hst-draft:"))).toBe(true);
  view.unmount();
  await sealRecovery();
  expect(Object.keys(window.sessionStorage).some((k) => k.startsWith("hst-"))).toBe(false);
});

test("only what changed is sent, and a reason only with a status that needs one", () => {
  const base = item("day_1", { stage: "days_1_5", suggested_date: "2026-10-19", can_move_date: true, note: "" });
  const draft = { status: "open", reason: "", note: "", suggested_date: "2026-10-19" };
  expect(itemChanges(base, draft)).toEqual({});
  expect(itemChanges(base, { ...draft, suggested_date: "" })).toEqual({});
  expect(itemChanges(base, { ...draft, suggested_date: "2026-10-20" })).toEqual({ suggested_date: "2026-10-20" });
  expect(itemChanges(base, { ...draft, status: "done", reason: "typed for skipped" })).toEqual({ status: "done" });
  expect(itemChanges(base, { ...draft, status: "skipped", reason: " Left early " })).toEqual({ status: "skipped", reason: "Left early" });
});
