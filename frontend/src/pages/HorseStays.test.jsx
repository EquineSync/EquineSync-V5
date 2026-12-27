import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { HorseStaysList, HorseStayDetail, ArrivalEntryLink, itemChanges, openableKinds } from "./HorseStays";
import { sealRecovery } from "../lib/recoveryLifecycle";
import { withArrivals, ARRIVALS_ITEM } from "../components/Sidebar";
import { api } from "../lib/api";
import { resetArrivalsAvailable } from "../lib/arrivalsCapability";

let mockUser = { id: "groom-1", role: "groom", barn_id: "barn-b" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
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
  mockUser = { id: "groom-1", role: "groom", barn_id: "barn-b" };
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
  expect(screen.getByRole("link", { name: "Arrivals and Departures" })).toHaveAttribute("href", "/horse-stays");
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

test("Horse → Arrival & Departure appears only where the feature is on", async () => {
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

// ---- departures and opening cases ---------------------------------------------

const departureStay = (extra = {}) => stay({
  kind: "departure", readiness: null, arrival: null, can_record_arrival: false,
  plan: { departure_type: "physical_departure", planned_date: "2026-11-15", destination: "Cedar Yard" },
  departure: null, care_continues: "Current care, feeding and turnout continue at this barn until the departure is recorded.",
  obligations: [], open_obligations: 0, can_record_departure: true, can_change_plan: true, can_add_obligation: true,
  my_roles: ["management"],
  stages: [{ stage: "last_week", items: [item("records_handoff", { stage: "last_week" })] },
    { stage: "departure_day", items: [] }, { stage: "after_departure", items: [] }],
  ...extra,
});

test("a horse's list offers to open an arrival or plan a departure, and opens the new case", async () => {
  mockUser = { id: "mgr", role: "barn_manager", barn_id: "barn-b" };
  api.get.mockImplementation((url) => (url === "/horse-stays"
    ? Promise.resolve({ data: { items: [] } }) : Promise.resolve({ data: departureStay({ id: "hst_new" }) })));
  api.post.mockResolvedValue({ data: departureStay({ id: "hst_new" }) });
  renderAt("/horse-stays?horse_id=h-1");
  fireEvent.change(await screen.findByTestId("horse-stay-open-kind"), { target: { value: "departure" } });
  expect(screen.getByTestId("horse-stay-open-submit")).toBeDisabled();
  fireEvent.change(screen.getByTestId("horse-stay-open-date"), { target: { value: "2026-11-15" } });
  fireEvent.click(screen.getByTestId("horse-stay-open-submit"));
  await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/horse-stays/hst_new"));
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe("/horse-stays");
  expect(body).toEqual(expect.objectContaining({ horse_id: "h-1", kind: "departure", departure_type: "physical_departure", planned_date: "2026-11-15" }));
});

test("a departure says care continues, moves its date and records the departure as a fact", async () => {
  api.get.mockResolvedValue({ data: departureStay() });
  api.post.mockResolvedValueOnce({ data: departureStay({ version: 4, plan: { departure_type: "physical_departure", planned_date: "2026-11-20" } }) });
  api.post.mockResolvedValueOnce({ data: departureStay({ care_continues: null, can_record_departure: false,
    departure: { actual_at: "2026-11-15T15:00:00Z", local_date: "2026-11-15", location: "Barn B", departed_with: "Smith Transport", records_handed: "partly" } }) });
  renderAt("/horse-stays/hst_1");
  expect(await screen.findByTestId("horse-stay-care-continues")).toHaveTextContent("continue at this barn");
  fireEvent.change(screen.getByTestId("horse-stay-plan-date"), { target: { value: "2026-11-20" } });
  fireEvent.click(screen.getByTestId("horse-stay-plan-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horse-stays/hst_1/plan", expect.objectContaining({ planned_date: "2026-11-20", version: 3 })));
  fireEvent.change(await screen.findByTestId("horse-stay-departure-at"), { target: { value: "2026-11-15T10:00" } });
  fireEvent.click(screen.getByTestId("horse-stay-departure-save"));
  await screen.findByTestId("horse-stay-departed");
  const [url, body] = api.post.mock.calls[1];
  expect(url).toBe("/horse-stays/hst_1/departure");
  expect(body.actual_at).toMatch(/^2026-11-15T/);
  expect(screen.getByTestId("horse-stay-departed")).toHaveTextContent("Records handed over: partly");
});

test("follow-up needs how it was settled, and financial follow-up says it settles nothing", async () => {
  const ob = { id: "hob_1", kind: "financial", description: "Final board invoice", responsible_role: "management", status: "open",
    rev: 0, disposition: null, reason: null, can_update: true, allowed_statuses: ["resolved", "waived"] };
  api.get.mockResolvedValue({ data: departureStay({ obligations: [ob], open_obligations: 1, can_record_departure: false,
    departure: { actual_at: "2026-11-15T15:00:00Z", local_date: "2026-11-15" } }) });
  api.post.mockResolvedValue({ data: departureStay({ obligations: [{ ...ob, status: "resolved", rev: 1, disposition: "Sent", allowed_statuses: ["open", "waived"] }] }) });
  renderAt("/horse-stays/hst_1");
  const row = await screen.findByTestId("horse-stay-follow-up-hob_1");
  expect(row).toHaveTextContent("settles or refunds nothing");
  fireEvent.change(screen.getByTestId("horse-stay-follow-up-status-hob_1"), { target: { value: "resolved" } });
  expect(screen.getByTestId("horse-stay-follow-up-save-hob_1")).toBeDisabled();
  fireEvent.change(screen.getByTestId("horse-stay-follow-up-text-hob_1"), { target: { value: "Sent to owner" } });
  fireEvent.click(screen.getByTestId("horse-stay-follow-up-save-hob_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe("/horse-stays/hst_1/obligations/hob_1");
  expect(body).toEqual(expect.objectContaining({ rev: 0, status: "resolved", disposition: "Sent to owner" }));
});

test("closing keeps open work open, and a case that did not happen is cancelled with a reason", async () => {
  api.get.mockResolvedValue({ data: departureStay({ can_close: false }) });
  api.post.mockResolvedValue({ data: departureStay({ status: "cancelled" }) });
  renderAt("/horse-stays/hst_1");
  const submit = await screen.findByTestId("horse-stay-finish-submit");
  expect(submit).toHaveTextContent("Cancel This Departure");
  expect(submit).toBeDisabled();
  fireEvent.change(screen.getByTestId("horse-stay-cancel-reason"), { target: { value: "Owner decided to stay" } });
  fireEvent.click(submit);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horse-stays/hst_1/finish",
    expect.objectContaining({ outcome: "cancelled", reason: "Owner decided to stay", version: 3 })));
});

test("changing a recorded outcome asks why, and a flagged review can be confirmed as still right", async () => {
  const done = item("day_1", { stage: "days_1_5", status: "done", rev: 2, flags: ["review_after_correction"], allowed_statuses: ["skipped", "not_applicable", "open"] });
  expect(itemChanges(done, { status: "open", reason: "", note: "", suggested_date: "" })).toEqual({ status: "open", reason: "" });
  api.get.mockResolvedValue({ data: stay({ stages: [{ stage: "days_1_5", items: [done] }] }) });
  api.post.mockResolvedValue({ data: stay({ stages: [{ stage: "days_1_5", items: [{ ...done, rev: 3, flags: [] }] }] }) });
  renderAt("/horse-stays/hst_1");
  expect(await screen.findByText(/Check this review is still right/)).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("horse-stay-confirm-day_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horse-stays/hst_1/items/day_1", expect.objectContaining({ rev: 2, status: "done" })));
});


test("only management opens arrivals; an owner plans departures; others see no open control", async () => {
  expect(openableKinds("barn_manager")).toEqual(["arrival", "departure"]);
  expect(openableKinds("horse_owner")).toEqual(["departure"]);
  expect(openableKinds("parent")).toEqual(["departure"]);
  expect(openableKinds("groom")).toEqual([]);
  expect(openableKinds("trainer")).toEqual([]);
  api.get.mockResolvedValue({ data: { items: [] } });
  const groom = renderAt("/horse-stays?horse_id=h-1");
  await screen.findByTestId("horse-stays-empty");
  expect(screen.queryByTestId("horse-stay-open")).not.toBeInTheDocument();
  groom.unmount();
  mockUser = { id: "olive", role: "horse_owner", barn_id: "barn-a" };
  renderAt("/horse-stays?horse_id=h-1");
  const kind = await screen.findByTestId("horse-stay-open-kind");
  expect([...kind.options].map((o) => o.value)).toEqual(["departure"]);
});

test("a planned date typed before someone else moved it is set aside, not sent over their change", async () => {
  api.get.mockResolvedValue({ data: departureStay() });
  const first = renderAt("/horse-stays/hst_1");
  fireEvent.change(await screen.findByTestId("horse-stay-plan-date"), { target: { value: "2026-11-20" } });
  fireEvent.change(screen.getByTestId("horse-stay-departure-at"), { target: { value: "2026-11-15T10:00" } });
  first.unmount();
  api.get.mockResolvedValue({ data: departureStay({ version: 5, plan: { departure_type: "physical_departure", planned_date: "2026-11-25" } }) });
  renderAt("/horse-stays/hst_1");
  expect(await screen.findByText(/planned date changed since your unsaved entry/)).toBeInTheDocument();
  expect(screen.getByTestId("horse-stay-plan-date")).toHaveValue("2026-11-25");
  expect(screen.getByTestId("horse-stay-plan-save")).toBeDisabled();
  expect(screen.getByTestId("horse-stay-departure-at")).toHaveValue("2026-11-15T10:00");  // departure details kept
});

test("a service ending lists what it leaves out as words, not as items to tick (FF-46-R007)", async () => {
  const reason = "Not part of a service ending: the horse stays.";
  api.get.mockResolvedValue({ data: departureStay({
    plan: { departure_type: "service_ending", planned_date: "2026-11-20", destination: null },
    stages: [{ stage: "last_week", items: [item("records_handoff", { stage: "last_week" })], not_applicable: [] },
      { stage: "departure_day", items: [], not_applicable: [
        { key: "space_released", title: "Space released", reason },
        { key: "space_cleaned", title: "Space cleaned", reason }] },
      { stage: "after_departure", items: [], not_applicable: [] }],
  }) });
  renderAt("/horse-stays/hst_1");
  const left = await screen.findByTestId("not-applicable-departure_day");
  expect(left).toHaveTextContent(`${reason} Not on this checklist: Space released; Space cleaned.`);
  expect(left.tagName).toBe("P");
  expect(screen.queryByTestId("not-applicable-last_week")).toBeNull();
  expect(screen.queryByTestId("not-applicable-after_departure")).toBeNull();
});

// The title and the buttons name the case with a capital; sentences keep the lowercase word. Any kind but a departure reads as an arrival.
test.each([["arrival", "arrival", "Arrival"], ["departure", "departure", "Departure"], ["visit", "arrival", "Arrival"]])(
  "a case of kind %s is named in the title and on its cancel button, and as %s in a sentence", async (kind, word, name) => {
    const make = kind === "departure" ? departureStay : stay;
    api.get.mockResolvedValue({ data: make({ kind, my_roles: ["management"], can_record_arrival: false, can_record_departure: false }) });
    renderAt("/horse-stays/hst_1");
    expect((await screen.findByRole("heading", { level: 1 })).textContent).toBe(`Bella: ${name}`);
    expect(screen.getByRole("button", { name: `Cancel This ${name}` })).toBeInTheDocument();
    expect(screen.getByText(`If this ${word} is not going to happen, cancel it with a reason.`)).toBeInTheDocument();
  });

test.each([["arrival", "Arrival"], ["departure", "Departure"]])("a recorded %s is named %s on its correct and close buttons", async (kind, name) => {
  const make = kind === "departure" ? departureStay : stay;
  const event = { actual_at: "2026-10-20T14:30:00Z", local_date: "2026-10-20", location: "Stall 7", received_by_name: "Groom" };
  api.get.mockResolvedValue({ data: make({ [kind]: event, my_roles: ["management"], can_record_arrival: false, can_record_departure: false, can_close: true, can_correct: true }) });
  renderAt("/horse-stays/hst_1");
  expect(await screen.findByRole("button", { name: `Correct the ${name}` })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: `Close This ${name}` })).toBeInTheDocument();
});
