import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import TrainingEventTravel from "./TrainingEventTravel";
import { estimateFields } from "../components/EventEstimates";
import { api } from "../lib/api";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn() } }));
const base = "/training-events/e1";
const event = { id: "e1", title: "Harvest Show", status: "open", can_manage: true,
  entries: [{ id: "en1", state: "entered", rider_id: "r1", rider_name: "Casey", horse_id: "h1", horse_name: "Raven" }] };
const trip = { id: "t1", version: 4, kind: "trailer", direction: "to_event", label: "First trailer",
  planned_departure_at: "2026-12-01T08:00", planned_arrival_at: "2026-12-01T09:00", load: [{ horse_id: "h1", order: 1 }],
  checklist: [{ id: "ch1", label: "Bring feed", done: false }], observations: [], status: { horses_loaded: [], departed: false, arrived: false } };
const logistics = { event_id: "e1", trips: [trip], stabling: [{ horse_id: "h1", stall: "Stall 8", nights: ["2026-12-01"], version: 2 }], flags: [] };
const line = { kind: "hauling", label: "Hauling", basis: "shared", cents: 334,
  inputs: { amount_cents: 1000, parties: 3 }, method: "10.00 shared equally by 3 parties; 1 remaining cent(s) to the first parties" };
const estimates = { event_id: "e1", version: 3, estimate_version: "a4", label: "Estimate only: not an invoice, a charge or a promised price.",
  parties: { r1: { lines: [line], total_cents: 334 } }, items: [{ id: "c1", label: "Hauling", kind: "hauling", amount_cents: 1000, basis: "shared" }] };
const itinerary = { group: { event: { id: "e1", title: "Harvest Show" }, divisions: ["Open"], duty_sections: [], attendance_rule: "optional",
  trips: [{ label: "Group bus", direction: "to_event" }], roster: null }, personal: { entries: [{ entry_id: "en1", rider_name: "Casey", state: "entered",
  division: "Open", guardian_review: "drafted_by_guardian", ride_time: { at: "2026-12-01T09:10", ring: "North", source_version: "Sheet 4" } }],
  duties: [{ section: "Return", label: "Put away boots", status: "assigned" }], stabling: [], trips: [], documents: [{ entry_id: "en1", ready: null, requirements: [] }] },
  itinerary_version: "it-copy-7", acknowledged_version: null, changed_since_acknowledged: false,
  location_sharing: { consented: false, can_consent: false, history: [], note: "Optional. Attendance never depends on it. EquineSync does not collect your location yet." } };
let answers;
function open(section, staff = true, actor = {}) {
  mockUser = { id: "actor", role: staff ? "trainer" : "parent", barn_id: "local", minor_status: "adult", ...actor };
  if (!staff) answers[base] = { ...event, can_manage: false, entries: undefined, my_entries: event.entries };
  return render(<MemoryRouter initialEntries={[base + "/" + section]}><Routes>
    <Route path={"/training-events/:eventId/" + section} element={<TrainingEventTravel section={section} />} />
  </Routes></MemoryRouter>);
}
beforeEach(() => {
  jest.clearAllMocks();
  answers = { "/training-events/capabilities": { available: true }, [base]: event,
    [base + "/logistics"]: logistics, [base + "/estimate"]: estimates, [base + "/itinerary"]: itinerary, "/staff-portal/staff-directory": [], "/trainer/directory": { items: [] } };
  api.get.mockImplementation(async url => {
    if (!(url in answers)) throw Error("Unexpected read " + url);
    return { data: typeof answers[url] === "function" ? await answers[url]() : answers[url] };
  });
});

test("FF-17-R004 each trip separates its plan from physical loading and arrival and lists stabling nights", async () => {
  open("transport");
  await screen.findByText("First trailer");
  expect(screen.queryByText(/Arrival not recorded/i)).not.toBeNull();
  expect(screen.queryByText(/Departure not recorded/i)).not.toBeNull();
  expect(screen.queryAllByText(/Raven/).length).toBeGreaterThan(0);
  expect(screen.queryByText(/Stall 8/)).not.toBeNull();
  expect(screen.queryByText(/Planned departure.*2026-12-01 08:00/i)).not.toBeNull();
  expect(screen.queryByText(/Planned arrival.*2026-12-01 09:00/i)).not.toBeNull();
  expect(screen.queryByText(/Loading order 1.*Raven.*Not currently marked loaded/i)).not.toBeNull();
});

test("FF-17-R004 checking a preparation item sends its version once and focuses the confirmed outcome", async () => {
  let finish;
  api.post.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  open("transport");
  const check = await screen.findByRole("button", { name: /mark Bring feed done/i });
  fireEvent.click(check); fireEvent.click(check);
  expect(check).toBeDisabled();
  expect(api.post).toHaveBeenCalledTimes(1);
  const [url, body] = api.post.mock.calls[0];
  expect([url, body.done, body.version]).toEqual([base + "/trips/t1/checklist/ch1", true, 4]);
  expect(body.request_id).toEqual(expect.any(String));
  const saved = { ...logistics, trips: [{ ...trip, version: 5, checklist: [{ ...trip.checklist[0], done: true }] }] };
  answers[base + "/logistics"] = saved;
  await act(async () => finish({ data: saved }));
  expect(screen.queryByText("Checklist updated.")).toHaveFocus();
});

test("FF-17-R006 the adult sees the server’s estimate, shared inputs and party share separately", async () => {
  answers[base + "/estimate"] = { ...estimates, items: undefined, parties: { r1: { lines: [line,
    { kind: "coaching", label: "Coaching", basis: "per_rider", cents: 921, inputs: { amount_cents: 921 }, method: "9.21 per rider" }], total_cents: 1255 } }, my_budgets: { r1: { max_cents: 57613, share_with_trainer: false } } };
  open("costs", false);
  await waitFor(() => expect(screen.queryByText(line.method)).not.toBeNull());
  expect(screen.queryByText("Hauling · 3.34")).not.toBeNull();
  expect(screen.queryByText("Coaching · 9.21")).not.toBeNull();
  expect(screen.queryByText("Estimated total · 12.55")).not.toBeNull();
  expect(screen.queryByText(/Base amount · 10.00.*Parties: 3/)).not.toBeNull();
  expect(screen.queryByText(estimates.label)).not.toBeNull();
  expect(screen.queryByRole("button", { name: /save estimate/i })).toBeNull();
  expect(screen.queryByText(/576\.13|57613/)).toBeNull();
  expect(screen.queryAllByDisplayValue(/576\.13|57613/)).toHaveLength(0);
});

test("FF-17-R007 personal duties, approvals and ride time are separate from the shared itinerary", async () => {
  answers[base + "/itinerary"] = { ...itinerary, group: { ...itinerary.group, trips: [
    { ...itinerary.group.trips[0], my_horses: [{ horse_name: "Private horse", order: 3 }] }] } };
  open("itinerary", false);
  const mine = await screen.findByRole("region", { name: "Your itinerary" });
  const group = screen.getByRole("region", { name: "Group itinerary" });
  expect(within(group).queryByText(/Group bus/)).not.toBeNull();
  expect(within(group).queryByText(/Casey|Put away boots|Drafted by guardian|Private horse/i)).toBeNull();
  expect(within(mine).queryByText(/Put away boots/)).not.toBeNull();
  expect(within(mine).queryByText(/Drafted by guardian/i)).not.toBeNull();
  expect(within(mine).queryByText(/Sheet 4/)).not.toBeNull();
  expect(screen.queryByText(itinerary.location_sharing.note)).not.toBeNull();
});

test("FF-17-R007 acknowledging uses the exact itinerary version and does not set location consent", async () => {
  let finish;
  api.post.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  open("itinerary", false);
  fireEvent.click(await screen.findByRole("button", { name: "Acknowledge itinerary" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0].slice(0, 2)).toEqual([base + "/itinerary/acknowledge", { version: "it-copy-7" }]);
  expect(screen.queryByText("Itinerary acknowledged.")).toBeNull();
  const confirmed = { ...itinerary, acknowledged_version: itinerary.itinerary_version };
  answers[base + "/itinerary"] = confirmed;
  await act(async () => finish({ data: confirmed }));
  await waitFor(() => expect(screen.queryByText("Itinerary acknowledged.")).toHaveFocus());
  expect(screen.queryByText(/Location consent.*not given/i)).not.toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.put).not.toHaveBeenCalled();
  expect(api.patch).not.toHaveBeenCalled();
});

test.each([["transport", "logistics"], ["costs", "estimate"], ["itinerary", "itinerary"]])(
  "FF-17-R004/R006/R007 %s states distinguish loading, failed read, retry and refusal", async (section, endpoint) => {
    let reject;
    answers[base + "/" + endpoint] = () => new Promise((_resolve, no) => { reject = no; });
    open(section);
    await waitFor(() => expect(typeof reject).toBe("function"));
    expect(screen.queryByText(/loading/i)).not.toBeNull();
    await act(async () => reject(new Error("offline")));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Try again" })).not.toBeNull());
    answers[base + "/" + endpoint] = () => Promise.reject({ response: { status: 403, data: { detail: "PRIVATE DENIAL" } } });
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.queryByText(/unavailable/i)).not.toBeNull());
    expect(screen.queryByText(/PRIVATE DENIAL/)).toBeNull();
  });

test("FF-17-R004 a family sees its own trip order and observed state without staff plans or writes", async () => {
  answers[base + "/logistics"] = { ...logistics, trips: [{ id: "t1", kind: "trailer", direction: "to_event", label: "Morning trip",
    departed: false, arrived: false, my_horses: [{ horse_id: "h1", order: 2, loaded: true }], notes: "Private trip note", checklist: [{ id: "private", label: "Private checklist item" }], observations: [{ id: "o1", note: "Private observation" }] }],
    flags: [{ code: "private_flag", horse_id: "h1" }] };
  open("transport", false);
  await screen.findByText("Morning trip");
  expect(screen.queryByText(/private trip note|private checklist item|private observation|private flag/i)).toBeNull();
  expect(screen.queryByRole("button", { name: /save trip|create trip/i })).toBeNull();
  expect(screen.queryByText(/Loading order 2.*Raven.*Recorded loaded/i)).not.toBeNull();
});

test("FF-17-R004 a failed trip write keeps the request ID for an explicit retry", async () => {
  api.post.mockRejectedValueOnce(new Error("uncertain")).mockResolvedValueOnce({ data: logistics });
  open("transport");
  const check = await screen.findByRole("button", { name: /mark Bring feed done/i });
  fireEvent.click(check);
  await waitFor(() => expect(check).toBeEnabled());
  fireEvent.click(check);
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].request_id).toBe(api.post.mock.calls[0][1].request_id);
});

test("FF-17-R007 an expired sign-in on acknowledgment clears the entire personal and group itinerary", async () => {
  api.post.mockRejectedValue({ response: { status: 401 } });
  open("itinerary", false);
  const mine = await screen.findByRole("region", { name: "Your itinerary" });
  const group = screen.getByRole("region", { name: "Group itinerary" });
  expect(within(group).queryByText(/Group bus/)).not.toBeNull();
  for (const pattern of [/Casey/, /Put away boots/, /Drafted by guardian/i, /09:10/, /North/, /Sheet 4/]) {
    expect(within(mine).queryAllByText(pattern).length).toBeGreaterThan(0);
  }
  fireEvent.click(screen.getByRole("button", { name: "Acknowledge itinerary" }));
  await waitFor(() => expect(screen.queryByRole("link", { name: "Sign in again" })?.getAttribute("href")).toBe("/login"));
  expect(screen.queryByRole("region", { name: "Your itinerary" })).toBeNull();
  expect(screen.queryByRole("region", { name: "Group itinerary" })).toBeNull();
  expect(screen.queryAllByText(/Casey|Put away boots|Group bus|Harvest Show|09:10|North|Sheet 4|Drafted by guardian/i)).toHaveLength(0);
});

test("FF-17-R004 staff can plan rider transport separately from observed horse loading", async () => {
  api.post.mockResolvedValue({ data: logistics });
  open("transport");
  fireEvent.click(await screen.findByRole("button", { name: "Add trip" }));
  fireEvent.change(screen.getByLabelText("Trip label"), { target: { value: "Second bus" } });
  fireEvent.change(screen.getByLabelText("Trip type"), { target: { value: "rider_transport" } });
  fireEvent.change(screen.getByLabelText("Planned departure at the barn"), { target: { value: "2026-12-02T08:00" } });
  fireEvent.click(screen.getByRole("button", { name: "Save trip" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe(base + "/trips");
  expect(body).toMatchObject({ label: "Second bus", kind: "rider_transport", planned_departure_at: "2026-12-02T08:00", load: [] });
  expect(body).not.toHaveProperty("observations");
});

test("FF-17-R004 a changed trip sends its saved version and an explicit cancellation needs a reason", async () => {
  api.patch.mockResolvedValue({ data: logistics });
  api.post.mockResolvedValue({ data: logistics });
  open("transport");
  fireEvent.click(await screen.findByRole("button", { name: "Edit First trailer" }));
  fireEvent.change(screen.getByLabelText("Trip label"), { target: { value: "Revised trailer" } });
  fireEvent.click(screen.getByRole("button", { name: "Save trip" }));
  await waitFor(() => expect(api.patch).toHaveBeenCalledTimes(1));
  expect(api.patch.mock.calls[0].slice(0, 2)).toEqual([base + "/trips/t1", expect.objectContaining({ version: 4, label: "Revised trailer" })]);
  fireEvent.click(await screen.findByRole("button", { name: "Cancel First trailer" }));
  fireEvent.change(screen.getByLabelText("Reason for cancellation"), { target: { value: "Carrier unavailable" } });
  fireEvent.click(screen.getByRole("button", { name: "Confirm cancellation" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0].slice(0, 2)).toEqual([base + "/trips/t1/cancel", expect.objectContaining({ version: 4, reason: "Carrier unavailable" })]);
});

test("FF-17-R004 observation and stabling writes use the selected horse and actual barn-local time", async () => {
  api.post.mockResolvedValue({ data: logistics });
  api.put.mockResolvedValue({ data: logistics });
  open("transport");
  fireEvent.click(await screen.findByRole("button", { name: "Record observation for First trailer" }));
  fireEvent.change(screen.getByLabelText("Observation"), { target: { value: "loaded" } });
  fireEvent.change(screen.getByLabelText("Observed horse"), { target: { value: "h1" } });
  fireEvent.change(screen.getByLabelText("Observed at the barn"), { target: { value: "2026-12-01T08:10" } });
  fireEvent.click(screen.getByRole("button", { name: "Save observation" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0].slice(0, 2)).toEqual([base + "/trips/t1/observations", expect.objectContaining({
    version: 4, kind: "loaded", at: "2026-12-01T08:10", horse_id: "h1" })]);
  fireEvent.click(await screen.findByRole("button", { name: "Edit stabling for Raven" }));
  fireEvent.change(screen.getByLabelText("Stall"), { target: { value: "Stall 9" } });
  fireEvent.click(screen.getByRole("button", { name: "Save stabling" }));
  await waitFor(() => expect(api.put).toHaveBeenCalledTimes(1));
  expect(api.put.mock.calls[0].slice(0, 2)).toEqual([base + "/stabling/h1", expect.objectContaining({ version: 2, stall: "Stall 9", nights: ["2026-12-01"] })]);
});

test("FF-17-R006 changing a shared estimate submits the planned amount and basis without charging", async () => {
  api.put.mockResolvedValue({ data: estimates });
  open("costs");
  fireEvent.click(await screen.findByRole("button", { name: "Edit estimate" }));
  fireEvent.change(screen.getByLabelText("Amount in cents"), { target: { value: "1200" } });
  fireEvent.click(screen.getByRole("button", { name: "Save estimate" }));
  await waitFor(() => expect(api.put).toHaveBeenCalledTimes(1));
  expect(api.put.mock.calls[0].slice(0, 2)).toEqual([base + "/estimate", expect.objectContaining({
    version: 3, items: [{ kind: "hauling", label: "Hauling", amount_cents: 1200, basis: "shared" }] })]);
  expect(api.post).not.toHaveBeenCalled();
});

test("FF-17-R006 the minor's direct cost URL does not read or render an estimate", async () => {
  open("costs", false, { role: "rider", minor_status: "minor_13_to_17" });
  await act(async () => {});
  expect(screen.queryByText(/unavailable/i)).not.toBeNull();
  expect(api.get.mock.calls.map(([path]) => path)).not.toContain(base + "/estimate");
});

test.each([true, false])("FF-17-R006 estimate-only state strips budget properties for staff=%s", can_manage => {
  const answer = { ...estimates, shared_budgets: { r1: 81400 }, my_budgets: { r1: { max_cents: 57613 } } };
  const view = estimateFields(answer, { can_manage });
  expect(view.parties.r1.total_cents).toBe(334);
  expect(Object.keys(view)).not.toContain("shared_budgets");
  expect(Object.keys(view)).not.toContain("my_budgets");
});

test("FF-17-R004 a conflict rereads the trip version and waits for another explicit click", async () => {
  const latest = { ...logistics, trips: [{ ...trip, version: 9 }] };
  api.post.mockImplementationOnce(async () => { answers[base + "/logistics"] = latest; throw { response: { status: 409, data: { detail: { code: "trip_changed" } } } }; })
    .mockResolvedValueOnce({ data: latest });
  open("transport");
  fireEvent.click(await screen.findByRole("button", { name: /mark Bring feed done/i }));
  await waitFor(() => expect(screen.queryByText(/review the latest details/i)).not.toBeNull());
  const button = await screen.findByRole("button", { name: /mark Bring feed done/i });
  expect(api.post).toHaveBeenCalledTimes(1);
  fireEvent.click(button);
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls.map(call => call[1].version)).toEqual([4, 9]);
  expect(api.post.mock.calls[1][1].request_id).not.toBe(api.post.mock.calls[0][1].request_id);
});

test("FF-17-R004 a refused trip action hides the section's data and focuses a neutral outcome", async () => {
  api.post.mockRejectedValue({ response: { status: 403, data: { detail: "PRIVATE REASON" } } });
  open("transport");
  fireEvent.click(await screen.findByRole("button", { name: /mark Bring feed done/i }));
  await waitFor(() => expect(screen.queryByText("Transport and stabling is unavailable.")).toHaveFocus());
  expect(screen.queryByText("First trailer")).toBeNull();
  expect(screen.queryByText(/PRIVATE REASON/)).toBeNull();
});

test("FF-17-R004 missing observed status is retryable instead of asserting there is no arrival", async () => {
  answers[base + "/logistics"] = { ...logistics, trips: [{ ...trip, status: { horses_loaded: [], departed: false } }] };
  open("transport");
  await waitFor(() => expect(screen.queryByRole("alert")?.textContent || "").toContain("Transport and stabling could not be loaded"));
  expect(screen.queryByText(/Arrival not recorded/i)).toBeNull();
});

test("FF-17-R007 a late itinerary acknowledgment cannot repopulate a new account at the same event", async () => {
  let finish;
  api.post.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  const page = open("itinerary", false);
  fireEvent.click(await screen.findByRole("button", { name: "Acknowledge itinerary" }));
  expect(api.post).toHaveBeenCalledTimes(1);
  mockUser = { ...mockUser, id: "different-family" };
  answers[base + "/itinerary"] = { ...itinerary, personal: { ...itinerary.personal, entries: [{ entry_id: "en2", rider_name: "New family rider" }],
    duties: [], documents: [] } };
  page.rerender(<MemoryRouter initialEntries={[base + "/itinerary"]}><Routes>
    <Route path="/training-events/:eventId/itinerary" element={<TrainingEventTravel section="itinerary" />} />
  </Routes></MemoryRouter>);
  await waitFor(() => expect(screen.queryByText("New family rider")).not.toBeNull());
  await act(async () => finish({ data: { ...itinerary, acknowledged_version: itinerary.itinerary_version } }));
  expect(screen.queryByText("New family rider")).not.toBeNull();
  expect(screen.queryAllByText(/Casey|Put away boots|Itinerary acknowledged\./)).toHaveLength(0);
});

test.each([["transport", "No transport trips are planned."], ["costs", "No party estimates are available for this event."],
  ["itinerary", "No entries are on your itinerary."]])("FF-17 %s gives its own empty state after a successful read", async (section, empty) => {
  answers[base + "/logistics"] = { event_id: event.id, trips: [], stabling: [], flags: [] };
  answers[base + "/estimate"] = { ...estimates, parties: {}, items: undefined };
  answers[base + "/itinerary"] = { ...itinerary, personal: { entries: [], duties: [], stabling: [], trips: [], documents: [] } };
  open(section, false);
  await waitFor(() => expect(screen.queryByText(empty)).not.toBeNull());
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
});

test("FF-17-R004 after event cancellation staff can record and correct an actual observation on a continuing trip", async () => {
  answers[base] = { ...event, status: "cancelled" };
  const observation = { id: "o1", kind: "loaded", at: "2026-12-01T08:08", horse_id: "h1", note: "Loading bay" };
  answers[base + "/logistics"] = { ...logistics, trips: [{ ...trip, cancelled: false, observations: [observation] }] };
  api.post.mockResolvedValue({ data: answers[base + "/logistics"] });
  open("transport");
  await screen.findByText("First trailer");
  expect(screen.queryByRole("button", { name: "Record observation for First trailer" })).not.toBeNull();
  const correct = screen.queryByRole("button", { name: /Correct loaded at/ });
  expect(correct).not.toBeNull();
  fireEvent.click(correct);
  fireEvent.change(screen.getByLabelText("Reason for correction"), { target: { value: "Checked the signed time" } });
  fireEvent.change(screen.getByLabelText("Observed at the barn"), { target: { value: "2026-12-01T08:10" } });
  fireEvent.click(screen.getByRole("button", { name: "Save observation" }));
  await waitFor(() => expect(screen.queryByText("Observation saved.")).toHaveFocus());
  expect(api.post.mock.calls[0].slice(0,2)).toEqual([base + "/trips/t1/observations", expect.objectContaining({
    version: 4, kind: "loaded", horse_id: "h1", corrects_observation_id: "o1", at: "2026-12-01T08:10", note: "Checked the signed time" })]);
  expect(screen.queryAllByRole("button", { name: /add trip|edit first trailer|edit stabling|mark bring feed/i })).toHaveLength(0);
});

test("FF-17-R004 after event cancellation staff may cancel a not-departed trip and the cancelled trip stops accepting observations", async () => {
  answers[base] = { ...event, status: "cancelled" };
  api.post.mockResolvedValue({ data: { ...logistics, trips: [{ ...trip, version: 5, cancelled: true }] } });
  open("transport");
  await screen.findByText("First trailer");
  const cancel = screen.queryByRole("button", { name: "Cancel First trailer" });
  expect(cancel).not.toBeNull();
  fireEvent.click(cancel);
  fireEvent.change(screen.getByLabelText("Reason for cancellation"), { target: { value: "Trip no longer needed" } });
  fireEvent.click(screen.getByRole("button", { name: "Confirm cancellation" }));
  await waitFor(() => expect(screen.queryByText("Trip cancelled.")).toHaveFocus());
  expect(api.post.mock.calls[0].slice(0,2)).toEqual([base + "/trips/t1/cancel", expect.objectContaining({ version: 4, reason: "Trip no longer needed" })]);
  expect(screen.queryAllByRole("button", { name: /record observation for first trailer|cancel first trailer/i })).toHaveLength(0);
});

test("FF-17-R007 actual own loading position and current acknowledgment stay private to the personal view", async () => {
  answers[base + "/itinerary"] = { ...itinerary, acknowledged_version: itinerary.itinerary_version, location_sharing: {
    ...itinerary.location_sharing, consented: true, can_consent: true }, personal: { ...itinerary.personal,
    trips: [{ label: "My bus", direction: "to_event", my_horses: [{ horse_name: "Raven", order: 2 }] }] } };
  open("itinerary", false);
  const personal = await screen.findByRole("region", { name: "Your itinerary" });
  expect(within(personal).queryByText(/Loading order 2.*Raven/)).not.toBeNull();
  expect(within(screen.getByRole("region", { name: "Group itinerary" })).queryByText(/My bus|Raven/)).toBeNull();
  expect(screen.queryByText(/you have acknowledged this version/i)).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Acknowledge itinerary" })).toBeNull();
  expect(screen.queryByText(/Location consent · Given/i)).not.toBeNull();
  expect(api.put).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
});

test("FF-17-R004 a refused staff directory offers the available trainer directory for responsibility", async () => {
  answers["/staff-portal/staff-directory"] = () => Promise.reject({ response: { status: 403 } });
  answers["/trainer/directory"] = { items: [{ id: "trainer1", full_name: "Morgan Trainer" }] };
  open("transport");
  fireEvent.click(await screen.findByRole("button", { name: "Add trip" }));
  await waitFor(() => expect(screen.queryByRole("option", { name: "Morgan Trainer" })).not.toBeNull());
  expect(api.get.mock.calls.some(([url]) => url === "/trainer/directory")).toBe(true);
});

test.each(["staff", "family"])("FF-17-R004 %s sees the latest loading state after a recorded unloading", async actor => {
  const observations = ["loaded", "unloaded"].map((kind,i) => ({ id: "o" + i, kind, horse_id: "h1", at: "2026-12-01T0" + (7+i) + ":00" }));
  const returned = actor === "staff" ? { ...trip, observations } : {
    id: trip.id, kind: trip.kind, direction: trip.direction, label: trip.label, my_horses: [{ horse_id: "h1", order: 1, loaded: false }],
    departed: false, arrived: false };
  answers[base + "/logistics"] = { ...logistics, trips: [returned] };
  open("transport", actor === "staff");
  await screen.findByRole("heading", { name: trip.label });
  if (actor === "staff") {
    expect(screen.queryByRole("button", { name: "Correct loaded at 2026-12-01 07:00" })).not.toBeNull();
    expect(screen.queryByRole("button", { name: "Correct unloaded at 2026-12-01 08:00" })).not.toBeNull();
  }
  expect(screen.queryByText(/Loading order 1.*Raven/)?.textContent).toContain("Not currently marked loaded");
});

test.each([
  ["trip_departed", "The trip has departed. Record subsequent changes as observations."],
  ["event_cancelled", "This event is cancelled."],
  ["unrecognized_conflict", "This change could not be applied. Review the details before trying again."]
])("FF-17-R004 %s explains a refused trip change and preserves the cancellation draft", async (code, message) => {
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code, message: "PRIVATE COPY" } } } });
  open("transport");
  fireEvent.click(await screen.findByRole("button", { name: "Cancel First trailer" }));
  fireEvent.change(screen.getByLabelText("Reason for cancellation"), { target: { value: "Trailer unavailable" } });
  fireEvent.click(screen.getByRole("button", { name: "Confirm cancellation" }));
  await waitFor(() => expect(document.activeElement?.textContent).toBe(message));
  expect(screen.queryByLabelText("Reason for cancellation")?.value).toBe("Trailer unavailable");
  expect(screen.queryByText(/PRIVATE COPY|Trip cancelled\./)).toBeNull();
  expect(api.get.mock.calls.filter(([url]) => url === base + "/logistics")).toHaveLength(1);
  expect(api.post).toHaveBeenCalledTimes(1);
});
