import React from "react";
import { act, fireEvent, isInaccessible, render, screen, waitFor, within } from "@testing-library/react";
import { computeAccessibleDescription, computeAccessibleName } from "dom-accessibility-api";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import TrainingEventTravel from "./TrainingEventTravel";
import { estimateFields } from "../components/EventEstimates";
import EventEstimateReviews from "../components/EventEstimateReview";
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
const estimates = { my_budgets: {}, event_id: "e1", version: 3, estimate_version: "a4", label: "Estimate only: not an invoice, a charge or a promised price.",
  parties: { r1: { lines: [line], total_cents: 334 } }, items: [{ id: "c1", label: "Hauling", kind: "hauling", amount_cents: 1000, basis: "shared" }] };
const itinerary = { group: { event: { id: "e1", title: "Harvest Show" }, divisions: ["Open"], duty_sections: [], attendance_rule: "optional",
  trips: [{ label: "Group bus", direction: "to_event" }], roster: null }, personal: { entries: [{ entry_id: "en1", rider_name: "Casey", state: "entered",
  division: "Open", guardian_review: "drafted_by_guardian", ride_time: { at: "2026-12-01T09:10", ring: "North", source_version: "Sheet 4" } }],
  duties: [{ section: "Return", label: "Put away boots", status: "assigned" }], stabling: [], trips: [], documents: [{ entry_id: "en1", ready: null, requirements: [] }] },
  itinerary_version: "it-copy-7", acknowledged_version: null, changed_since_acknowledged: false,
  location_sharing: { consented: false, can_consent: false, history: [], note: "Optional. Attendance never depends on it. EquineSync does not collect your location yet." } };
let answers;
function open(section, staff = true, actor = {}, Wrapper = React.Fragment) {
  mockUser = { id: "actor", role: staff ? "trainer" : "parent", barn_id: "local", minor_status: "adult", ...actor };
  if (!staff && typeof answers[base] !== "function") answers[base] = { ...answers[base], can_manage: false, entries: undefined, my_entries: answers[base].my_entries || event.entries };
  return render(<Wrapper><MemoryRouter initialEntries={[base + "/" + section]}><Routes>
    <Route path={"/training-events/:eventId/" + section} element={<TrainingEventTravel section={section} />} />
  </Routes></MemoryRouter></Wrapper>);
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
  expect(screen.queryByText(/Stall 8.*2026-12-01/)).not.toBeNull();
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
  expect(screen.queryByText("Hauling · $3.34")).not.toBeNull();
  expect(screen.queryByText("Coaching · $9.21")).not.toBeNull();
  expect(screen.queryByText("Estimated total · $12.55")).not.toBeNull();
  expect(screen.queryByText(/Base amount · \$10\.00.*Parties: 3/)).not.toBeNull();
  expect(screen.queryByText(estimates.label)).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Edit estimate" })).toBeNull();
  expect(screen.queryByText("Spending limit · $576.13")).not.toBeNull();
});

test("FF-17-R007 personal duties, approvals and ride time are separate from the shared itinerary", async () => {
  answers[base + "/itinerary"] = { ...itinerary, group: { ...itinerary.group, trips: [
    { ...itinerary.group.trips[0], my_horses: [{ horse_name: "Private horse", order: 3 }] }] } };
  open("itinerary", false);
  const mine = await screen.findByRole("region", { name: "Your Itinerary" });
  const group = screen.getByRole("region", { name: "Group Itinerary" });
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
  expect(screen.queryByRole("button", { name: /add trip|edit morning trip|record observation|edit stabling/i })).toBeNull();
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
  const mine = await screen.findByRole("region", { name: "Your Itinerary" });
  const group = screen.getByRole("region", { name: "Group Itinerary" });
  expect(within(group).queryByText(/Group bus/)).not.toBeNull();
  for (const pattern of [/Casey/, /Put away boots/, /Drafted by guardian/i, /09:10/, /North/, /Sheet 4/]) {
    expect(within(mine).queryAllByText(pattern).length).toBeGreaterThan(0);
  }
  fireEvent.click(screen.getByRole("button", { name: "Acknowledge itinerary" }));
  await waitFor(() => expect(screen.queryByRole("link", { name: "Sign in again" })?.getAttribute("href")).toBe("/login"));
  expect(screen.queryByRole("region", { name: "Your Itinerary" })).toBeNull();
  expect(screen.queryByRole("region", { name: "Group Itinerary" })).toBeNull();
  expect(screen.queryAllByText(/Casey|Put away boots|Group bus|Harvest Show|09:10|North|Sheet 4|Drafted by guardian/i)).toHaveLength(0);
});

test("FF-17-R004 staff can plan rider transport separately from observed horse loading", async () => {
  api.post.mockResolvedValue({ data: logistics });
  open("transport");
  fireEvent.click(await screen.findByRole("button", { name: "Add trip" }));
  expect(screen.queryByLabelText("Planned departure (barn time)")).not.toBeNull();
  expect(screen.queryByLabelText("Planned arrival (barn time)")).not.toBeNull();
  fireEvent.change(screen.getByLabelText("Trip label"), { target: { value: "Second bus" } });
  fireEvent.change(screen.getByLabelText("Trip type"), { target: { value: "rider_transport" } });
  fireEvent.change(screen.getByLabelText("Planned departure (barn time)"), { target: { value: "2026-12-02T08:00" } });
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
  fireEvent.click(screen.getByRole("button", { name: "Confirm cancellation" }));
  expect(api.post).not.toHaveBeenCalled();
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
  fireEvent.change(screen.getByLabelText("Observed at (barn time)"), { target: { value: "2026-12-01T08:10" } });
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
  const amount = screen.queryByLabelText("Amount in dollars");
  expect(amount?.value).toBe("10.00");
  fireEvent.change(amount, { target: { value: "300.29" } });
  fireEvent.click(screen.getByRole("button", { name: "Save estimate" }));
  await waitFor(() => expect(api.put).toHaveBeenCalledTimes(1));
  expect(api.put.mock.calls[0].slice(0, 2)).toEqual([base + "/estimate", expect.objectContaining({
    version: 3, items: [{ kind: "hauling", label: "Hauling", amount_cents: 30029, basis: "shared" }] })]);
  expect(api.post).not.toHaveBeenCalled();
});

test.each(["minor_13_to_17", null])("FF-17-R006 the %s age rider's direct cost URL does not read or render an estimate", async status => {
  open("costs", false, { role: "rider", minor_status: status });
  await act(async () => {});
  expect(screen.queryByText(/unavailable/i)).not.toBeNull();
  expect(api.get.mock.calls.map(([path]) => path)).not.toContain(base + "/estimate");
});

test("FF-36-R006 the staff projection keeps only the shared limits the server returned and drops the family's own fields", () => {
  const answer = { ...estimates, shared_budgets: { r1: 81400 }, my_budgets: { r1: { max_cents: 57613 } }, trainer_linked: ["r1"] };
  const view = estimateFields(answer, { can_manage: true });
  expect(view.parties.r1.total_cents).toBe(334);
  expect(view.shared_budgets).toEqual({ r1: 81400 });
  expect(Object.keys(view)).not.toContain("my_budgets");
  expect(Object.keys(view)).not.toContain("trainer_linked");
  expect(estimateFields({ ...estimates, shared_budgets: undefined }, { can_manage: true }).shared_budgets).toEqual({});
});

test("FF-36-R006 the rider's trainer sees the shared limit in words; with none returned, no limit is shown", async () => {
  answers[base + "/estimate"] = { ...estimates, shared_budgets: { r1: 81400 } };
  const shared = open("costs");
  await screen.findByRole("heading", { name: "Casey" });
  expect(screen.queryByText("Shared spending limit · $814.00")).not.toBeNull();
  expect(screen.queryByText("This limit was shared with you as Casey’s trainer. It doesn’t authorise spending or set a cap.")).not.toBeNull();
  expect(screen.queryByRole("button", { name: /limit/i })).toBeNull();
  shared.unmount();
  answers[base + "/estimate"] = { ...estimates, shared_budgets: {} };
  open("costs");
  await screen.findByRole("heading", { name: "Casey" });
  expect(screen.queryByText(/Shared spending limit|shared with you as/)).toBeNull();
  expect(screen.queryByText(/shared with you as/)).toBeNull();
});

test.each([
  ["a shared limit that is not whole cents", true, { shared_budgets: { r1: "814" } }],
  ["shared limits that are not keyed by rider", true, { shared_budgets: [81400] }],
  ["a trainer answer that is not a list", false, { trainer_linked: "r1", items: undefined }],
  ["a trainer answer with a non-text rider", false, { trainer_linked: [1], items: undefined }],
])("FF-36-R006 %s is not read as an answer", async (_, staff, change) => {
  answers[base + "/estimate"] = { ...estimates, ...change };
  open("costs", staff);
  await act(async () => {});
  expect(screen.queryByRole("button", { name: "Try again" })).not.toBeNull();
  expect(screen.queryByText(/Shared spending limit|Spending limit ·|Share this limit/)).toBeNull();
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

test.each([["transport", "No transport trips are planned for your horses."], ["costs", "No party estimates are available for this event."],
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
  fireEvent.click(screen.getByRole("button", { name: "Save observation" }));
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("Reason for correction"), { target: { value: "Checked the signed time" } });
  fireEvent.change(screen.getByLabelText("Observed at (barn time)"), { target: { value: "2026-12-01T08:10" } });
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

test("FF-17-R007 planned loading order and current acknowledgment stay within the personal itinerary", async () => {
  answers[base + "/itinerary"] = { ...itinerary, acknowledged_version: itinerary.itinerary_version, location_sharing: {
    ...itinerary.location_sharing, consented: true, can_consent: true }, personal: { ...itinerary.personal,
    trips: [{ label: "My bus", direction: "to_event", my_horses: [{ horse_name: "Raven", order: 2 }] }] } };
  open("itinerary", false);
  const personal = await screen.findByRole("region", { name: "Your Itinerary" });
  expect(within(personal).queryByText(/Planned loading order 2.*Raven/)).not.toBeNull();
  expect(within(screen.getByRole("region", { name: "Group Itinerary" })).queryByText(/My bus|Raven/)).toBeNull();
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

test.each([true, false])("FF-17-R004 empty transport and stabling scope the message to the viewer (staff=%s)", async staff => {
  answers[base + "/logistics"] = { event_id: "e1", trips: [], flags: [], stabling: [] };
  open("transport", staff);
  await screen.findByRole("heading", { name: "Stabling" });
  expect(screen.queryByText(staff ? "No transport trips are planned." : "No transport trips are planned for your horses.")).not.toBeNull();
  expect(screen.queryByText(staff ? "No stabling is recorded." : "No stabling is recorded for your horses.")).not.toBeNull();
});

test("FF-17-R007 the empty personal itinerary only describes the family's horses while the group trip remains visible", async () => {
  open("itinerary", false);
  const mine = within(await screen.findByRole("region", { name: "Your Itinerary" }));
  expect(mine.queryByText("No trips are planned for your horses.")).not.toBeNull();
  expect(within(screen.getByRole("region", { name: "Group Itinerary" })).queryByText(/Group bus/)).not.toBeNull();
});

test("FF-17-R004 checklist and correction actions wait for the trainer to keep or discard a typed trip edit", async () => {
  answers[base + "/logistics"] = { ...logistics, trips: [{ ...trip, observations: [{ id: "o1", kind: "loaded", at: "2026-12-01T08:05", horse_id: "h1" }] }] };
  api.patch.mockResolvedValue({ data: answers[base + "/logistics"] });
  open("transport");
  fireEvent.click(await screen.findByRole("button", { name: "Edit First trailer" }));
  fireEvent.change(screen.getByLabelText("Trip notes"), { target: { value: "Keep my revised notes" } });
  const checklist = screen.getByRole("button", { name: "Mark Bring feed done" });
  const correct = screen.getByRole("button", { name: /Correct loaded/ });
  expect([checklist.disabled, correct.disabled]).toEqual([true, true]);
  fireEvent.click(checklist); fireEvent.click(correct);
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.queryByLabelText("Trip notes")?.value).toBe("Keep my revised notes");
  expect(screen.queryByText(/save or cancel.*before/i)).not.toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Save trip" }));
  await waitFor(() => expect(api.patch).toHaveBeenCalledTimes(1));
  expect(api.patch.mock.calls[0][1]).toMatchObject({ version: 4, notes: "Keep my revised notes" });
  await waitFor(() => expect(screen.queryByRole("button", { name: "Mark Bring feed done" })?.disabled).toBe(false));
});

test.each([["transport", "First trailer"], ["costs", "Estimate Lines"], ["itinerary", "Group Itinerary"]])(
  "FF-17 %s explains that the event was cancelled", async (section, ready) => {
    answers[base] = { ...event, status: "cancelled" };
    answers[base + "/itinerary"] = { ...itinerary, personal: null };
    open(section);
    await screen.findByRole("heading", { name: ready });
    expect(screen.queryByText("This event is cancelled.")).not.toBeNull();
  });

test("FF-17-R007 the newer cancelled group itinerary also announces cancellation", async () => {
  answers[base + "/itinerary"] = { ...itinerary, group: { ...itinerary.group, event: { ...itinerary.group.event, status: "cancelled" } } };
  open("itinerary", false);
  await screen.findByRole("heading", { name: "Group Itinerary" });
  expect(screen.queryByText("This event is cancelled.")).not.toBeNull();
});

test.each([base, base + "/estimate"])("FF-17-R006 a 401 on read %s clears the event and offers sign-in", async path => {
  answers[path] = () => Promise.reject({ response: { status: 401 } });
  open("costs", false);
  await act(async () => {});
  expect(screen.queryByRole("link", { name: "Sign in again" })?.getAttribute("href")).toBe("/login");
  expect(screen.queryByRole("main")).toBeNull();
  expect(screen.queryAllByText(/Harvest Show|Casey|Hauling/)).toHaveLength(0);
});

test.each([["source.reference is required.", "Enter the source reference."],
  ["Internal value PRIVATE_FIELD", "Check the values and try again."]])("FF-17 a 422 gives a plain-language outcome for %s", async (detail, message) => {
  api.post.mockRejectedValueOnce({ response: { status: 422, data: { detail } } });
  open("transport");
  fireEvent.click(await screen.findByRole("button", { name: "Mark Bring feed done" }));
  await waitFor(() => expect(document.activeElement?.textContent).toBe(message));
  expect(screen.queryByText(detail)).toBeNull();
});

test("FF-17-R006 guardians who can sign Casey up for events read and edit the same child's spending limit", async () => {
  let current = { ...estimates, items: undefined, my_budgets: {} };
  answers[base + "/estimate"] = () => current;
  const writes = [];
  api.put.mockImplementation(async (path, body) => {
    writes.push([mockUser.id, path, body.rider_id, body.version, body.max_cents, body.share_with_trainer]);
    current = { ...current, version: current.version + 1,
      my_budgets: { ...current.my_budgets, [body.rider_id]: { max_cents: body.max_cents, share_with_trainer: body.share_with_trainer } } };
    return { data: current };
  });
  const first = open("costs", false, { id: "guardian-a" });
  await screen.findByRole("heading", { name: "Casey" });
  expect(screen.queryByText("If Casey is a child, every guardian who can sign Casey up for events shares this one limit and can see and change it. Casey does not see it.")).not.toBeNull();
  const edit = async amount => {
    const button = screen.queryByRole("button", { name: "Edit limit for Casey" });
    expect(button).not.toBeNull();
    fireEvent.click(button);
    fireEvent.change(screen.getByLabelText("Spending limit in dollars"), { target: { value: amount } });
    fireEvent.click(screen.getByRole("button", { name: "Save limit" }));
    await waitFor(() => expect(screen.queryByText("Spending limit saved.")).not.toBeNull());
  };
  await edit("300");
  first.unmount();
  const second = open("costs", false, { id: "guardian-b" });
  await screen.findByRole("heading", { name: "Casey" });
  expect(screen.queryByText("If Casey is a child, every guardian who can sign Casey up for events shares this one limit and can see and change it. Casey does not see it.")).not.toBeNull();
  expect(screen.queryByText("Spending limit · $300.00")).not.toBeNull();
  await edit("325.29");
  second.unmount();
  open("costs", false, { id: "guardian-a" });
  await screen.findByRole("heading", { name: "Casey" });
  expect(screen.queryByText("Spending limit · $325.29")).not.toBeNull();
  expect(writes).toEqual([["guardian-a", base + "/budget", "r1", 3, 30000, false],
    ["guardian-b", base + "/budget", "r1", 4, 32529, false]]);
});

async function saveLimit(amount) {
  fireEvent.click(await screen.findByRole("button", { name: "Edit limit for Casey" }));
  fireEvent.change(screen.getByLabelText("Spending limit in dollars"), { target: { value: amount } });
  fireEvent.click(screen.getByRole("button", { name: "Save limit" }));
}

test("FF-17-R006 a family's limit is saved against the limit's own version, beside the estimate's", async () => {
  const read = { ...estimates, items: undefined, version: 9, limit_versions: { r1: 2 }, adult_riders: [] };
  answers[base + "/estimate"] = read;
  api.put.mockResolvedValue({ data: { ...read, limit_versions: { r1: 3 }, my_budgets: { r1: { max_cents: 30000, share_with_trainer: false } } } });
  open("costs", false);
  await saveLimit("300");
  await waitFor(() => expect(screen.queryByText("Spending limit saved.")).not.toBeNull());
  expect(api.put.mock.calls.map(([path, body]) => [path, body.rider_id, body.version, body.limit_version, body.max_cents]))
    .toEqual([[base + "/budget", "r1", 9, 2, 30000]]);
});

test("FF-17-R006 a limit that changed elsewhere is read again, and the form is cleared", async () => {
  answers[base + "/estimate"] = { ...estimates, items: undefined, limit_versions: { r1: 0 } };
  api.put.mockImplementationOnce(async () => {
    answers[base + "/estimate"] = { ...estimates, items: undefined, limit_versions: { r1: 1 }, my_budgets: { r1: { max_cents: 41200, share_with_trainer: false } } };
    throw { response: { status: 409, data: { detail: { code: "limit_changed" } } } };
  });
  open("costs", false);
  await saveLimit("300");
  await waitFor(() => expect(screen.queryByText("Spending limit · $412.00")).not.toBeNull());
  expect(screen.queryByText(/This event changed\. Review the latest details before trying again\. Any unsaved form entries were cleared\./)).not.toBeNull();
  expect(screen.queryByLabelText("Spending limit in dollars")).toBeNull();
});

test.each([
  [["r1"], "Everyone who can agree to Casey’s event costs at this barn shares this one limit and can see and change it."],
  [[], "Every guardian who can sign Casey up for events shares this one limit and can see and change it. Casey does not see it."],
])("FF-17-R006 the family read says whether the rider is an adult, so the limit says who shares it without \"if\" (%j)", async (adults, words) => {
  answers[base + "/estimate"] = { ...estimates, items: undefined, adult_riders: adults };
  open("costs", false);
  await screen.findByRole("heading", { name: "Casey" });
  expect(screen.queryByText(words)).not.toBeNull();
  expect(screen.queryByText(/If Casey is a child/)).toBeNull();
});

test.each([["limit versions", { adult_riders: [] }], ["adult riders", { limit_versions: { r1: 0 } }]])("FF-17-R006 an answer without %s still shows the limit", async (_, given) => {
  answers[base + "/estimate"] = { ...estimates, items: undefined, ...given, my_budgets: { r1: { max_cents: 41200, share_with_trainer: false } } };
  open("costs", false);
  await act(async () => {});
  expect(screen.queryByText("Spending limit · $412.00")).not.toBeNull();
});

test.each([["a negative limit version", { limit_versions: { r1: -1 } }], ["limit versions that are not whole numbers", { limit_versions: { r1: "2" } }],
  ["limit versions that are not kept by rider", { limit_versions: [1] }], ["adult riders that are not a list of ids", { adult_riders: { r1: true } }],
  ["adult riders that are one word", { adult_riders: "r1" }]])("FF-17-R006 an answer with %s shows no limit", async (_, change) => {
  answers[base + "/estimate"] = { ...estimates, items: undefined, ...change };
  open("costs", false);
  await act(async () => {});
  expect(screen.queryByRole("button", { name: "Edit limit for Casey" })).toBeNull();
});

test.each([false, true])("FF-36-R006 a currently shared family limit stays shared unless the adult unticks it, even with no trainer now (%s)", async stop => {
  const saved = { ...estimates, items: undefined, my_budgets: { r1: { max_cents: 100, share_with_trainer: true } } };
  answers[base + "/estimate"] = saved;
  api.put.mockResolvedValue({ data: saved });
  open("costs", false);
  await screen.findByRole("heading", { name: "Casey" });
  const edit = screen.queryByRole("button", { name: "Edit limit for Casey" });
  expect(edit).not.toBeNull();
  fireEvent.click(edit);
  expect(screen.queryByLabelText("Spending limit in dollars")?.value).toBe("1.00");
  const revoke = screen.queryByRole("checkbox", { name: "Share this limit with Casey’s trainer" });
  expect(revoke).not.toBeNull();
  expect(revoke.checked).toBe(true);
  if (stop) fireEvent.click(revoke);
  fireEvent.change(screen.getByLabelText("Spending limit in dollars"), { target: { value: "0" } });
  fireEvent.click(screen.getByRole("button", { name: "Save limit" }));
  await waitFor(() => expect(api.put).toHaveBeenCalledTimes(1));
  expect(api.put.mock.calls[0].slice(0,2)).toEqual([base + "/budget", { rider_id: "r1",
    version: 3, max_cents: 0, share_with_trainer: !stop, request_id: expect.any(String) }]);
});

test("FF-36-R006 a rider with no trainer gets no share option and one line says why; removing the maximum is explicit", async () => {
  const saved = { ...estimates, items: undefined, my_budgets: { r1: { max_cents: 0, share_with_trainer: false } }, trainer_linked: [] };
  answers[base + "/estimate"] = saved;
  api.put.mockResolvedValue({ data: { ...saved, my_budgets: {} } });
  open("costs", false);
  await screen.findByRole("heading", { name: "Casey" });
  expect(screen.queryByText("Spending limit · $0.00")).not.toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Edit limit for Casey" }));
  expect(screen.queryAllByRole("checkbox", { name: /shar/i })).toHaveLength(0);
  expect(screen.queryByText("Casey has no trainer at this barn yet, so this limit can’t be shared.")).not.toBeNull();
  expect(screen.queryByText(/Shared with|Not shared with|seen only by/)).toBeNull();
  expect(screen.queryByText("If you share it, trainers and managers at this barn, barn administrators, and people given training-management access here can see it.")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Remove limit" }));
  await waitFor(() => expect(api.put).toHaveBeenCalledTimes(1));
  expect(api.put.mock.calls[0].slice(0,2)).toEqual([base + "/budget", { rider_id: "r1",
    version: 3, max_cents: null, share_with_trainer: false, request_id: expect.any(String) }]);
  await waitFor(() => expect(screen.queryByText("Spending limit removed.")).not.toBeNull());
});

test("FF-36-R006 a rider with a trainer: the family can share a new limit with that trainer, told who sees it", async () => {
  answers[base + "/estimate"] = { ...estimates, items: undefined, my_budgets: {}, trainer_linked: ["r1"] };
  api.put.mockResolvedValue({ data: { ...estimates, items: undefined, version: 4, trainer_linked: ["r1"],
    my_budgets: { r1: { max_cents: 40000, share_with_trainer: true } } } });
  open("costs", false);
  await screen.findByRole("heading", { name: "Casey" });
  expect(screen.queryByText("A shared limit is seen only by Casey’s own trainers at this barn, not by barn managers, administrators or people given training-management access. Sharing doesn’t authorise spending or set a cap.")).not.toBeNull();
  expect(screen.queryByText(/has no trainer/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Edit limit for Casey" }));
  const share = screen.getByRole("checkbox", { name: "Share this limit with Casey’s trainer" });
  expect(share.checked).toBe(false);
  fireEvent.click(share);
  fireEvent.change(screen.getByLabelText("Spending limit in dollars"), { target: { value: "400" } });
  fireEvent.click(screen.getByRole("button", { name: "Save limit" }));
  await waitFor(() => expect(screen.queryByText("Spending limit saved.")).not.toBeNull());
  expect(api.put.mock.calls[0].slice(0, 2)).toEqual([base + "/budget", { rider_id: "r1",
    version: 3, max_cents: 40000, share_with_trainer: true, request_id: expect.any(String) }]);
  expect(screen.queryByText("Shared with Casey’s trainer.")).not.toBeNull();
});

test("FF-36-R006 a limit left unshared says so, and saving it does not share it", async () => {
  answers[base + "/estimate"] = { ...estimates, items: undefined, my_budgets: { r1: { max_cents: 100, share_with_trainer: false } }, trainer_linked: ["r1"] };
  api.put.mockResolvedValue({ data: answers[base + "/estimate"] });
  open("costs", false);
  await screen.findByRole("heading", { name: "Casey" });
  expect(screen.queryByText("Not shared with Casey’s trainer.")).not.toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Edit limit for Casey" }));
  fireEvent.click(screen.getByRole("button", { name: "Save limit" }));
  await waitFor(() => expect(api.put).toHaveBeenCalledTimes(1));
  expect(api.put.mock.calls[0][1].share_with_trainer).toBe(false);
});

test("FF-36-R006 a share refused because the rider no longer has a trainer says so in words", async () => {
  answers[base + "/estimate"] = { ...estimates, items: undefined, my_budgets: {}, trainer_linked: ["r1"] };
  api.put.mockRejectedValue({ response: { status: 409, data: { detail: { code: "no_rider_trainer", message: "server words" } } } });
  open("costs", false);
  await screen.findByRole("heading", { name: "Casey" });
  fireEvent.click(screen.getByRole("button", { name: "Edit limit for Casey" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Share this limit with Casey’s trainer" }));
  fireEvent.change(screen.getByLabelText("Spending limit in dollars"), { target: { value: "5" } });
  fireEvent.click(screen.getByRole("button", { name: "Save limit" }));
  expect(await screen.findByText("This rider has no trainer at this barn now, so the limit can’t be shared. Save it without sharing.")).not.toBeNull();
  expect(screen.queryByText("Spending limit saved.")).toBeNull();
});

test("FF-17-R006 a family may set only a server-returned eligible party's limit, irrespective of the event roster", async () => {
  answers[base] = { ...event, my_entries: [...event.entries, { ...event.entries[0], rider_id: "r2", rider_name: "Other entry" }] };
  answers[base + "/estimate"] = { ...estimates, my_budgets: {} };
  open("costs", false);
  await screen.findByRole("heading", { name: "Casey" });
  expect(screen.queryByRole("button", { name: "Edit limit for Casey" })).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Edit limit for Other entry" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Edit estimate" })).toBeNull();
});

test.each(["1.001", "1e2", "-1", "100000.01", ""])("FF-17-R006 an unsupported dollar estimate %p cannot produce a rounded or out-of-range write", async value => {
  open("costs");
  fireEvent.click(await screen.findByRole("button", { name: "Edit estimate" }));
  const amount = screen.queryByLabelText("Amount in dollars");
  expect(amount).not.toBeNull();
  fireEvent.change(amount, { target: { value } });
  fireEvent.click(screen.getByRole("button", { name: "Save estimate" }));
  expect(api.put).not.toHaveBeenCalled();
});

test("FF-17-R006 the family limit uses the family's own entry name and only the server's returned budget fields", async () => {
  answers[base] = () => ({ ...event, can_manage: false, my_entries: event.entries,
    entries: [{ ...event.entries[0], rider_name: "Private staff roster name" }] });
  const raw = { ...estimates, shared_budgets: { r2: 12345 },
    my_budgets: { r1: { max_cents: 250, share_with_trainer: false, set_by_user_id: "private" } } };
  answers[base + "/estimate"] = raw;
  open("costs", false);
  await screen.findByText(estimates.label);
  expect(screen.queryByRole("heading", { name: "Casey" })).not.toBeNull();
  expect(screen.queryByText(/Private staff roster name/)).toBeNull();
  expect(estimateFields(raw, { can_manage: false })).toEqual({ event_id: "e1", version: 3, label: estimates.label,
    parties: estimates.parties, my_budgets: { r1: { max_cents: 250, share_with_trainer: false } }, trainer_linked: [] });
  expect(estimateFields({ ...raw, trainer_linked: ["r1"] }, { can_manage: false }).trainer_linked).toEqual(["r1"]);
});
test("FF-17-R006 an existing eligible limit remains accessible without a current estimate for its party", async () => {
  answers[base + "/estimate"] = { ...estimates, parties: {}, my_budgets: { r1: { max_cents: 10000000, share_with_trainer: false } } };
  open("costs", false);
  await screen.findByText(estimates.label);
  expect(screen.queryByText("Spending limit · $100,000.00")).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Edit limit for Casey" })).not.toBeNull();
});
test("FF-17-R006 an unreadable sharing setting withholds edits until the family can reread the limit", async () => {
  answers[base + "/estimate"] = { ...estimates, my_budgets: { r1: { max_cents: 200 } } };
  open("costs", false);
  await act(async () => {});
  expect(screen.queryByRole("button", { name: "Try again" })).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Edit limit for Casey" })).toBeNull();
  expect(api.put).not.toHaveBeenCalled();
});

test.each(["trip_departed", "trip_cancelled", "event_cancelled"])("FF-17-R004 a %s refusal removes stale actions and reconciles the server state", async code => {
  const eventCancelled = code === "event_cancelled";
  let release;
  api.post.mockImplementationOnce(async () => {
    if (eventCancelled) {
      answers[base] = () => new Promise(resolve => { release = () => resolve({ ...event, status: "cancelled" }); });
    } else {
      const changed = { ...trip, cancelled: code === "trip_cancelled", status: { ...trip.status, departed: code === "trip_departed" } };
      answers[base + "/logistics"] = () => new Promise(resolve => { release = () => resolve({ ...logistics, trips: [changed] }); });
    }
    throw { response: { status: 409, data: { detail: { code } } } };
  });
  open("transport");
  if (eventCancelled) {
    fireEvent.click(await screen.findByRole("button", { name: "Add trip" }));
    fireEvent.change(screen.getByLabelText("Trip label"), { target: { value: "Late addition" } });
    fireEvent.click(screen.getByRole("button", { name: "Save trip" }));
  } else {
    fireEvent.click(await screen.findByRole("button", { name: "Cancel First trailer" }));
    fireEvent.change(screen.getByLabelText("Reason for cancellation"), { target: { value: "Missed departure" } });
    fireEvent.click(screen.getByRole("button", { name: "Confirm cancellation" }));
  }
  await act(async () => {});
  expect(typeof release).toBe("function");
  expect(screen.queryAllByRole("button", { name: /Confirm cancellation|Save trip|Add trip/ })).toHaveLength(0);
  expect(document.activeElement?.textContent).toMatch(/unsaved form entries were cleared/i);
  await act(async () => release());
  expect(screen.queryByRole("heading", { name: "First trailer" })).not.toBeNull();
  expect(screen.queryByDisplayValue("Late addition")).toBeNull();
  expect(screen.queryByLabelText("Reason for cancellation")).toBeNull();
  if (eventCancelled) {
    expect(screen.queryByText("This event is cancelled.")).not.toBeNull();
    expect(screen.queryAllByRole("button", { name: /Add trip|Edit First trailer|Mark Bring feed/ })).toHaveLength(0);
    expect(screen.queryByRole("button", { name: "Record observation for First trailer" })).not.toBeNull();
  } else {
    expect(screen.queryByRole("button", { name: "Cancel First trailer" })).toBeNull();
    if (code === "trip_departed") expect(screen.queryByText("Departure recorded")).not.toBeNull();
    else {
      expect(screen.queryByRole("button", { name: "Record observation for First trailer" })).toBeNull();
      expect(document.activeElement?.textContent).toBe("The trip was cancelled when you submitted this change. Any unsaved form entries were cleared.");
    }
  }
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("FF-17-R006 an adult viewing their own limit sees a child-only rule without an assertion about their own guardians", async () => {
  open("costs", false, { id: "adult-self", role: "rider", minor_status: "adult" });
  await screen.findByRole("heading", { name: "Casey" });
  expect(screen.queryByText("If Casey is a child, every guardian who can sign Casey up for events shares this one limit and can see and change it. Casey does not see it.")).not.toBeNull();
  expect(screen.queryByText("No spending limit is set.")).not.toBeNull();
  expect(screen.queryByText("This limit is shared by Casey's family. Any guardian of Casey can see it and change it.")).toBeNull();
  expect(screen.queryByRole("button", { name: "Edit limit for Casey" })).not.toBeNull();
  expect(api.get.mock.calls.map(([url]) => url)).toEqual(["/training-events/capabilities", base, base + "/estimate"]);
});

class RenderBoundary extends React.Component {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  render() { return this.state.failed ? <p>Render failed.</p> : this.props.children; }
}

test.each([
  ["transport", false, {}], ["costs", true, [null]], ["costs", false, [{ ...event.entries[0], rider_name: {} }]],
])("FF-17 %s validates the role-selected event roster (staff=%s) and retries its event read", async (section, staff, malformed) => {
  const key = staff ? "entries" : "my_entries";
  const valid = { ...event, can_manage: staff, [key]: event.entries };
  answers[base] = () => ({ ...valid, [key]: malformed });
  if (!staff && section === "transport") answers[base + "/logistics"] = { ...logistics, trips: [] };
  open(section, staff, {}, RenderBoundary);
  await act(async () => {});
  expect(screen.queryByRole("alert")?.textContent ?? "").toContain("Event could not be loaded.");
  const path = base + (section === "transport" ? "/logistics" : "/estimate");
  expect(api.get.mock.calls.map(([url]) => url)).not.toContain(path);
  answers[base] = valid;
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await act(async () => {});
  expect(api.get.mock.calls.map(([url]) => url)).toContain(path);
  expect(screen.queryByText("Render failed.")).toBeNull();
});

test("FF-17-R004 a departure refusal cannot restore an unconfirmed non-departed trip from the same version", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "trip_departed" } } } });
  open("transport");
  fireEvent.click(await screen.findByRole("button", { name: "Cancel First trailer" }));
  fireEvent.change(screen.getByLabelText("Reason for cancellation"), { target: { value: "No longer needed" } });
  fireEvent.click(screen.getByRole("button", { name: "Confirm cancellation" }));
  await act(async () => {});
  expect(screen.queryByRole("alert")?.textContent ?? "").toContain("Transport and stabling could not be loaded.");
  expect(screen.queryByRole("button", { name: "Cancel First trailer" })).toBeNull();
  answers[base + "/logistics"] = { ...logistics, trips: [{ ...trip, status: { ...trip.status, departed: true } }] };
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await act(async () => {});
  expect(screen.queryByText("Departure recorded")).not.toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("FF-17-R004 a later departure retraction restores the current action without misreporting why the earlier change failed", async () => {
  const corrected = { ...logistics, trips: [{ ...trip, version: trip.version + 1,
    observations: [{ id: "o1", kind: "departed", at: "2026-12-01T08:01", corrected_by: "o2" },
      { id: "o2", kind: "departed", at: "2026-12-01T08:01", retracted: true }],
    status: { ...trip.status, departed: false } }] };
  api.post.mockImplementationOnce(async () => {
    answers[base + "/logistics"] = corrected;
    throw { response: { status: 409, data: { detail: { code: "trip_departed" } } } };
  });
  open("transport");
  fireEvent.click(await screen.findByRole("button", { name: "Cancel First trailer" }));
  fireEvent.change(screen.getByLabelText("Reason for cancellation"), { target: { value: "Carrier unavailable" } });
  fireEvent.click(screen.getByRole("button", { name: "Confirm cancellation" }));
  await act(async () => {});
  expect(api.get.mock.calls.filter(([path]) => path === base + "/logistics")).toHaveLength(2);
  expect(screen.queryByText("Departure not recorded")).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Cancel First trailer" })?.disabled).toBe(false);
  expect(document.activeElement?.textContent).toBe("A recorded departure prevented your earlier change. Any unsaved form entries were cleared.");
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("adult rider confirms the privately addressed nominee on the party card", async () => {
  answers[base + "/estimate"] = { ...estimates, nomination_parties: ["r1"] };
  const path = base + "/estimate/r1/designations";
  answers[path + "/choices"] = { items: [], can_address: true, own_nomination: false, status: "unassigned", version: 0 };
  api.post.mockResolvedValueOnce({ data: { display_name: "Sam", choice_id: "selection" } })
    .mockResolvedValueOnce({ data: { status: "pending", version: 1 } });
  open("costs", false, { role: "rider" });
  fireEvent.change(await screen.findByLabelText("Adult’s email"), { target: { value: "sam@example.test" } });
  fireEvent.click(screen.getByRole("button", { name: "Find adult" }));
  fireEvent.click(await screen.findByRole("button", { name: "Nominate Sam" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[0].slice(0, 2)).toEqual([path + "/lookup", { email: "sam@example.test" }]);
  expect(api.post.mock.calls[1][1]).toEqual({ choice_id: "selection", request_id: expect.any(String) });
});

test("the personal page requires a fresh response to the revised Show estimate and retains the first review", async () => {
  mockUser = { id: "sam", role: "barn_owner", barn_id: "local" };
  const own = "/event-estimate-designations";
  const row = { id: "assignment", version: 2, status: "pending", event_title: "Show", rider_name: "Tia", barn_name: "TC Barn" };
  const path = own + "/assignment";
  answers[own] = { items: [row] };
  answers[own + "/subjects"] = { items: [] };
  const lines = parties => [
    { kind: "coaching", label: "Coaching", basis: "per_rider", cents: 15000, method: "150.00 per rider", inputs: { amount_cents: 15000 } },
    { kind: "stalls", label: "Stall", basis: "per_horse", cents: 4500, method: "45.00 per horse", inputs: { amount_cents: 4500, riders_sharing: 1 } },
    { ...line, cents: Math.floor(30001 / parties), method: "300.01 shared equally by " + parties + " parties",
      inputs: { amount_cents: 30001, parties } },
  ];
  const current = { estimate_version: "share-a", state: "shared", total_cents: 29500, lines: lines(3),
    shared_at: "2026-12-04T12:00:00+00:00", responded_at: null };
  const first = { ...current, state: "reviewed_for_planning", responded_at: "2026-12-04T12:05:00+00:00" };
  const revised = { ...current, estimate_version: "share-b", lines: lines(2), total_cents: 34500, shared_at: "2026-12-04T13:00:00+00:00" };
  const final = { ...revised, state: "declined", responded_at: "2026-12-04T13:05:00+00:00" };
  answers[path + "/review"] = { current, history: [] };
  api.post.mockImplementationOnce(async () => {
    answers[own] = { items: [{ ...row, status: "active" }] };
    return { data: { status: "active" } };
  }).mockImplementationOnce(async () => {
    answers[path + "/review"] = { current: first, history: [first] };
    return { data: first };
  }).mockImplementationOnce(async () => {
    answers[path + "/review"] = { current: final, history: [first, final] };
    return { data: final };
  });
  const page = render(<EventEstimateReviews />);
  const accept = await screen.findByRole("button", { name: "Accept planning review" });
  expect(screen.queryByText(/\$295\.00/)).not.toBeInTheDocument();
  fireEvent.click(accept);
  fireEvent.click(await screen.findByRole("button", { name: "View estimate" }));
  await screen.findByRole("heading", { name: /Current Estimate.*\$295\.00/ });
  fireEvent.click(await screen.findByRole("button", { name: "Reviewed for planning" }));
  await waitFor(() => expect(document.querySelector('time[datetime="2026-12-04T12:05:00+00:00"]')).toBeInTheDocument());
  page.unmount();
  answers[path + "/review"] = { current: revised, history: [first] };
  render(<EventEstimateReviews />);
  fireEvent.click(await screen.findByRole("button", { name: "View estimate" }));
  await screen.findByRole("heading", { name: /Current Estimate.*\$345\.00/ });
  const history = screen.getByRole("heading", { name: /Superseded Estimate.*\$295\.00/ }).closest("section");
  expect(within(history).getByText(/Reviewed for planning/)).toBeInTheDocument();
  expect(within(history).queryByRole("button")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Decline estimate" }));
  await waitFor(() => expect(document.querySelector('time[datetime="2026-12-04T13:05:00+00:00"]')).toBeInTheDocument());
  expect(screen.getByRole("heading", { name: /Superseded Estimate.*\$295\.00/ })).toBeInTheDocument();
  expect(api.post.mock.calls.map(([url, body]) => [url, body])).toEqual([
    [path + "/accept", { version: 2, accept: true, request_id: expect.any(String) }],
    [path + "/review", { decision: "reviewed_for_planning", designation_version: 2, estimate_version: "share-a", request_id: expect.any(String) }],
    [path + "/review", { decision: "declined", designation_version: 2, estimate_version: "share-b", request_id: expect.any(String) }],
  ]);
  expect(api.post.mock.calls[1][1].request_id).not.toBe(api.post.mock.calls[2][1].request_id);
  expect(api.get.mock.calls.every(([url]) => url.startsWith(own))).toBe(true);
});

test("FF-36-R001 TC Barn / Show / Tia keeps the $295 planning review when the payer refreshes and declines the $345 estimate", async () => {
  mockUser = { id: "lee", role: "parent", barn_id: "tc", minor_status: "adult" };
  const personal = "/event-estimate-designations";
  const assignment = { id: "tia-show", version: 7, status: "pending", barn_name: "TC Barn", event_title: "Show", rider_name: "Tia" };
  const path = personal + "/" + assignment.id;
  const coaching = { kind: "coaching", label: "Coaching", basis: "per_rider", cents: 15000,
    inputs: { amount_cents: 15000 }, method: "150.00 per rider" };
  const stall = { kind: "stalls", label: "Stall per night", basis: "per_horse", cents: 4500,
    inputs: { amount_cents: 4500, riders_sharing: 1 }, method: "45.00 per horse" };
  function hauling(cents, parties) {
    return { kind: "hauling", label: "Hauling", basis: "shared", cents, inputs: { amount_cents: 30001, parties },
      method: "300.01 shared equally by " + parties + " parties; 1 remaining cent(s) to the first parties" };
  }
  const original = { estimate_version: "share-first", state: "shared", lines: [coaching, stall, hauling(10000, 3)],
    total_cents: 29500, shared_at: "2026-12-04T12:00:00+00:00", responded_at: null };
  const reviewed = { ...original, state: "reviewed_for_planning", responded_at: "2026-12-04T12:05:00+00:00" };
  const revision = { estimate_version: "share-revised", state: "shared", lines: [coaching, stall, hauling(15000, 2)],
    total_cents: 34500, shared_at: "2026-12-04T13:00:00+00:00", responded_at: null };
  const declined = { ...revision, state: "declined", responded_at: "2026-12-04T13:07:00+00:00" };

  answers[personal] = { items: [assignment] };
  answers[personal + "/subjects"] = { items: [] };
  api.post.mockImplementationOnce(async () => {
    answers[personal] = { items: [{ ...assignment, status: "active" }] };
    answers[path + "/review"] = { current: original, history: [] };
    return { data: { id: assignment.id, version: assignment.version, status: "active" } };
  }).mockImplementationOnce(async () => {
    answers[path + "/review"] = { current: reviewed, history: [reviewed] };
    return { data: reviewed };
  }).mockImplementationOnce(async () => {
    answers[path + "/review"] = { current: declined, history: [reviewed, declined] };
    return { data: declined };
  });

  const responseAction = /^(Reviewed for planning|Decline estimate)$/;
  function section(name) {
    return within(screen.getByRole("heading", { name }).closest("section"));
  }
  function expectTime(view, stamp) {
    const displayedTime = new Date(stamp).toLocaleString().replace(/\s+/g, " ").trim();
    const time = view.getByText(displayedTime, { selector: "time" });
    expect(time).toBeVisible();
    expect(time).toHaveAttribute("datetime", stamp);
  }
  function expectLines(view, share, divisor) {
    const lines = view.getAllByRole("listitem");
    expect(lines).toHaveLength(3);
    expect(lines[0]).toHaveTextContent("Coaching · $150.00");
    expect(lines[1]).toHaveTextContent("Stall per night · $45.00");
    expect(lines[2]).toHaveTextContent("Hauling · " + share);
    expect(lines[2]).toHaveTextContent("300.01 shared equally by " + divisor + " parties");
    expect(lines[2]).toHaveTextContent("Base amount $300.01");
  }
  function expectOriginalReview(heading) {
    const view = section(heading);
    expectLines(view, "$100.00", 3);
    expect(view.getByText(/^Reviewed for planning/, { selector: "p" })).toBeVisible();
    expectTime(view, original.shared_at);
    expectTime(view, reviewed.responded_at);
    expect(view.queryByRole("button")).toBeNull();
  }

  render(<EventEstimateReviews />);
  const title = "TC Barn · Show · Tia";
  await screen.findByRole("heading", { name: title });
  const pending = section(title);
  expect(pending.getByText("Awaiting acceptance")).toBeVisible();
  expect(pending.queryByRole("list")).toBeNull();
  expect(screen.getByRole("main")).not.toHaveTextContent(/\$|Base amount/);
  expect(pending.queryByRole("button", { name: "View estimate" })).toBeNull();
  expect(pending.queryByRole("button", { name: responseAction })).toBeNull();
  expect(api.get.mock.calls.map(([url]) => url)).not.toContain(path + "/review");
  fireEvent.click(pending.getByRole("button", { name: "Accept planning review" }));
  fireEvent.click(await screen.findByRole("button", { name: "View estimate" }));

  const firstHeading = "Current Estimate · $295.00";
  await screen.findByRole("heading", { name: firstHeading });
  expectLines(section(firstHeading), "$100.00", 3);
  expect(section(firstHeading).getByText("Awaiting response")).toBeVisible();
  fireEvent.click(section(title).getByRole("button", { name: "Reviewed for planning" }));
  await waitFor(() => expectOriginalReview(firstHeading));
  expect(section(title).queryByRole("button", { name: responseAction })).toBeNull();

  answers[path + "/review"] = { current: revision, history: [reviewed] };
  fireEvent.click(section(title).getByRole("button", { name: "Refresh estimate" }));
  const newHeading = "Current Estimate · $345.00";
  const oldHeading = "Superseded Estimate · $295.00";
  await screen.findByRole("heading", { name: newHeading });
  const fresh = section(newHeading);
  expectLines(fresh, "$150.00", 2);
  expectTime(fresh, revision.shared_at);
  expect(fresh.getByText("Awaiting response")).toBeVisible();
  expectOriginalReview(oldHeading);
  expect(section(title).getAllByRole("button", { name: responseAction })).toHaveLength(2);
  fireEvent.click(section(title).getByRole("button", { name: "Decline estimate" }));
  await waitFor(() => expect(section(newHeading).getByText(/^Declined/, { selector: "p" })).toBeVisible());
  expectTime(section(newHeading), declined.responded_at);
  expectOriginalReview(oldHeading);
  expect(section(title).queryByRole("button", { name: responseAction })).toBeNull();

  const requestId = expect.stringMatching(/\S/);
  expect(api.post.mock.calls.map(([url, body]) => [url, body])).toEqual([
    [path + "/accept", { version: 7, accept: true, request_id: requestId }],
    [path + "/review", { designation_version: 7, estimate_version: "share-first", decision: "reviewed_for_planning", request_id: requestId }],
    [path + "/review", { designation_version: 7, estimate_version: "share-revised", decision: "declined", request_id: requestId }],
  ]);
  expect(api.post.mock.calls[2][1].request_id).not.toBe(api.post.mock.calls[1][1].request_id);
});

const partyChoicePath = base + "/estimate/r1/designations";
const personalReviews = "/event-estimate-designations";

test("an accepted payer recovers the current estimate and responds from the same personal assignment", async () => {
  mockUser = { id: "sam", role: "barn_owner", barn_id: "local", minor_status: "adult" };
  const assigned = { id: "ada-show", version: 4, status: "active", barn_name: "TC Barn", event_title: "Show", rider_name: "Ada" };
  const path = personalReviews + "/" + assigned.id + "/review";
  const coaching = cents => ({
    label: "Coaching", kind: "coaching", basis: "per_rider", cents, inputs: { amount_cents: cents },
    method: (cents / 100).toFixed(2) + " per rider",
  });
  const original = { estimate_version: "share-first", state: "reviewed_for_planning", total_cents: 15000,
    lines: [coaching(15000)], shared_at: "2026-12-01T12:00:00+00:00", responded_at: "2026-12-01T12:05:00+00:00" };
  const fresh = { estimate_version: "share-after-reopening", state: "shared", total_cents: 17500,
    lines: [coaching(17500)], shared_at: "2026-12-04T14:00:00+00:00", responded_at: null };
  const declined = { ...fresh, state: "declined", responded_at: "2026-12-04T14:05:00+00:00" };
  answers[personalReviews] = { items: [assigned] };
  answers[personalReviews + "/subjects"] = { items: [] };
  answers[path] = { current: null, history: [original], can_recover_current: true };
  api.post.mockImplementationOnce(async () => {
    answers[path] = { current: fresh, history: [original] };
    return { data: answers[path] };
  }).mockImplementationOnce(async () => {
    answers[path] = { current: declined, history: [original, declined] };
    return { data: declined };
  });
  function checkHistory() {
    const history = screen.getByRole("heading", { name: "Superseded Estimate · $150.00" }).closest("section");
    expect(within(history).getByText(/^Reviewed for planning/, { selector: "p" })).toBeVisible();
    expect([...history.querySelectorAll("time")].map(time => time.dateTime)).toEqual([original.shared_at, original.responded_at]);
    expect(within(history).queryByRole("button")).toBeNull();
  }

  render(<EventEstimateReviews />);
  fireEvent.click(await screen.findByRole("button", { name: "View estimate" }));
  await screen.findByRole("heading", { name: "Superseded Estimate · $150.00" });
  checkHistory();
  expect(screen.queryByRole("heading", { name: /Current Estimate/ })).toBeNull();
  expect(screen.queryAllByRole("button", { name: /accept planning review|manage nomination|reviewed for planning|decline estimate/i })).toHaveLength(0);
  expect(api.post).not.toHaveBeenCalled();
  const recovery = screen.queryByRole("button", { name: "Share current estimate" });
  expect(recovery).toBeInTheDocument();
  expect(recovery).toBeEnabled();
  fireEvent.click(recovery);
  await screen.findByRole("heading", { name: "Current Estimate · $175.00" });
  expect(screen.getByText("Awaiting response")).toBeVisible();
  checkHistory();
  fireEvent.click(screen.getByRole("button", { name: "Decline estimate" }));
  await waitFor(() => expect(screen.getByText(/^Declined/, { selector: "p" })).toBeVisible());
  checkHistory();
  expect(api.post.mock.calls.map(([url, body]) => [url, body])).toEqual([
    [path + "/recover-current", { designation_version: assigned.version, previous_estimate_version: original.estimate_version,
      request_id: expect.stringMatching(/\S/) }],
    [path, { designation_version: assigned.version, estimate_version: fresh.estimate_version,
      decision: "declined", request_id: expect.stringMatching(/\S/) }],
  ]);
  expect(api.post.mock.calls[0][1].request_id).not.toBe(api.post.mock.calls[1][1].request_id);
  expect(api.get.mock.calls.every(([url]) => [personalReviews, personalReviews + "/subjects", path].includes(url))).toBe(true);
});

const nominationChoices = (items, canAddress = false) => ({
  items, can_address: canAddress, own_nomination: false, status: "unassigned", version: 0,
});
const ambiguity = /ambig|same (?:display )?(?:name|date|details|title)|cannot (?:tell|identify|distinguish)|can.t (?:tell|identify|distinguish)|indistinguishable|more than one|identical|too similar/i;
const actionable = button => !button.disabled && button.getAttribute("aria-disabled") !== "true";

function expectPublicControlLabels(container) {
  const privateValue = /opaque-|example\.test|\$/i;
  expect(container.textContent).not.toMatch(privateValue);
  for (const el of within(container).queryAllByRole("button")) {
    expect(computeAccessibleName(el)).not.toMatch(privateValue);
    expect(computeAccessibleDescription(el)).not.toMatch(privateValue);
  }
}

function expectAmbiguityNotice(container) {
  const readablyShown = within(container).queryAllByText(ambiguity).filter(el => !isInaccessible(el));
  expect(readablyShown.length).toBeGreaterThan(0);
  expect(readablyShown[0]).toBeVisible();
}

test.each([
  ["same name", "Lee", "Lee"], ["normalized name", "  Lee   Ray ", "lee ray"],
  ["private-name fallback", "Named adult", "Named adult"],
])("paying guardian choices hold the %s collision and allow a distinct guardian", async (_, first, second) => {
  answers[base + "/estimate"] = { ...estimates, nomination_parties: ["r1"] };
  answers[partyChoicePath + "/choices"] = nominationChoices([
    { display_name: first, choice_id: "opaque-first" }, { display_name: second, choice_id: "opaque-second" },
    { display_name: "Jordan", choice_id: "opaque-jordan" },
  ]);
  api.post.mockResolvedValueOnce({ data: { id: "assignment", status: "pending", version: 1 } });
  open("costs", false);
  const card = await screen.findByRole("group", { name: "Planning reviewer" });
  const buttons = within(card).getAllByRole("button").filter(actionable);
  expect(buttons).toHaveLength(1);
  expect(buttons[0]).toHaveTextContent(/Jordan/);
  expect(buttons[0]).toHaveAccessibleName(/Jordan/);
  expectAmbiguityNotice(card);
  expectPublicControlLabels(card);
  fireEvent.click(buttons[0]);
  await waitFor(() => expect(api.post.mock.calls.map(([url, body]) => [url, body.choice_id]))
    .toEqual([[partyChoicePath, "opaque-jordan"]]));
});

test("an adult can distinguish self from an identically named privately addressed nominee", async () => {
  answers[base + "/estimate"] = { ...estimates, nomination_parties: ["r1"] };
  answers[partyChoicePath + "/choices"] = nominationChoices([{ display_name: "Ada", choice_id: "opaque-self" }], true);
  api.post.mockResolvedValueOnce({ data: { display_name: "Ada", choice_id: "opaque-addressed" } })
    .mockResolvedValueOnce({ data: { id: "assignment", status: "pending", version: 1 } });
  open("costs", false, { role: "rider" });
  const card = await screen.findByRole("group", { name: "Planning reviewer" });
  const view = within(card);
  fireEvent.change(view.getByLabelText(/adult.s email/i), { target: { value: "candidate@example.test" } });
  await act(async () => { fireEvent.click(view.getByRole("button", { name: /find adult/i })); });
  expect(api.post.mock.calls[0].slice(0, 2)).toEqual([partyChoicePath + "/lookup", { email: "candidate@example.test" }]);
  const buttons = view.getAllByRole("button").filter(b => actionable(b) && !/find adult/i.test(computeAccessibleName(b)));
  expect(buttons).toHaveLength(2);
  const self = /\b(me|myself|self|you|yourself)\b/i;
  const addressed = /addressed|looked up|found|entered|by email|selected adult/i;
  expect(buttons.filter(b => self.test(b.textContent) && self.test(computeAccessibleName(b)))).toHaveLength(1);
  const matches = buttons.filter(b => addressed.test(b.textContent) && addressed.test(computeAccessibleName(b)));
  expect(matches).toHaveLength(1);
  expectPublicControlLabels(card);
  fireEvent.click(matches[0]);
  await waitFor(() => expect(api.post.mock.calls.slice(1).map(([url, body]) => [url, body.choice_id]))
    .toEqual([[partyChoicePath, "opaque-addressed"]]));
});

function sameTitleReviews(audience, days) {
  mockUser = { id: "actor", role: audience === "nominee" ? "parent" : "rider", barn_id: "local", minor_status: "adult" };
  const rows = days.map((start_date, i) => {
    const party = { barn_name: "TC Barn", event_title: "Show", rider_name: "Ada", start_date };
    return audience === "nominee" ? { ...party, id: "opaque-assignment-" + i, version: 3, status: "pending" }
      : { ...party, rider_id: "opaque-rider", event_id: "opaque-event-" + i };
  });
  answers[personalReviews] = { items: audience === "nominee" ? rows : [] };
  answers[personalReviews + "/subjects"] = { items: audience === "nominator" ? rows : [] };
  render(<EventEstimateReviews />);
}

const showDates = ["2027-03-06", "2027-03-20"];
const datedShowCases = ["nominator", "nominee"].flatMap(audience => showDates.map(date => [audience, date]));
test.each(datedShowCases)("a %s identifies the same-title Show on %s and acts on that party", async (audience, selectedDate) => {
  const selected = showDates.indexOf(selectedDate);
  const nominationPath = i => `/training-events/opaque-event-${i}/estimate/opaque-rider/designations`;
  showDates.forEach((_, i) => {
    answers[nominationPath(i) + "/choices"] = nominationChoices([{ display_name: "Ada", choice_id: "opaque-choice-" + i }], true);
  });
  api.post.mockResolvedValueOnce({ data: { id: "opaque-assignment-" + selected,
    status: audience === "nominee" ? "active" : "pending", version: 3 } });
  await act(async () => { sameTitleReviews(audience, showDates); });
  const action = audience === "nominee" ? "Accept planning review" : "Manage nomination";
  expect(screen.getAllByRole("button", { name: action })).toHaveLength(2);
  const controls = showDates.map((date, i) => {
    const title = "TC Barn · Show · Ada · " + date;
    const heading = screen.getByRole("heading", { level: 2, name: title });
    expect(heading).toBeVisible();
    expect(heading).toHaveTextContent(title);
    const card = heading.closest("section");
    expect(card).toBeInTheDocument();
    const button = within(card).getByRole("button", { name: action });
    expect(button.closest("section")).toBe(card);
    expect(button).toBeVisible();
    expect(button).toBeEnabled();
    const describedDates = computeAccessibleDescription(button).match(/\b\d{4}-\d{2}-\d{2}\b/g) || [];
    expect(describedDates).toContain(date);
    expect(describedDates).not.toContain(showDates[1 - i]);
    return { card, button };
  });
  expect(controls[0].card).not.toBe(controls[1].card);
  expectPublicControlLabels(screen.getByRole("main"));
  fireEvent.click(controls[selected].button);
  if (audience === "nominator") {
    fireEvent.click(await within(controls[selected].card).findByRole("button", { name: /nominate.*(Ada|myself)/i }));
  }
  const expected = audience === "nominee"
    ? [personalReviews + "/opaque-assignment-" + selected + "/accept", { version: 3, accept: true, request_id: expect.any(String) }]
    : [nominationPath(selected), { choice_id: "opaque-choice-" + selected, request_id: expect.any(String) }];
  await waitFor(() => expect(api.post.mock.calls.map(([url, body]) => [url, body])).toEqual([expected]));
});

test.each(["nominator", "nominee"])("a %s has no actionable confirmation for two otherwise identical Show parties", async audience => {
  await act(async () => { sameTitleReviews(audience, ["2027-03-06", "2027-03-06"]); });
  const page = screen.getByRole("main");
  expect(within(page).queryAllByRole("button").filter(actionable)
    .filter(b => /accept|decline|end.*designation|nominat/i.test(computeAccessibleName(b)))).toHaveLength(0);
  expectAmbiguityNotice(page);
  expectPublicControlLabels(page);
  expect(api.post).not.toHaveBeenCalled();
});
