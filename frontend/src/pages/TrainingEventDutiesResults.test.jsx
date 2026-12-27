import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Routes, Route } from "react-router-dom";
import TrainingEventDutiesResults from "./TrainingEventDutiesResults";
import { api } from "../lib/api";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), put: jest.fn(), post: jest.fn(), patch: jest.fn(), delete: jest.fn() } }));
const base = "/training-events/fixture-event";
const entry = { id: "en1", state: "entered", rider_id: "r1", rider_name: "Casey", horse_id: "h1", horse_name: "Raven", division_id: "d1" };
const event = { id: "fixture-event", title: "Spring clinic", status: "closed", discipline: "Jumping",
  entries: [entry], can_manage: true, divisions: [{ id: "d1", name: "Jumping" }] };
const duties = { event_id: event.id, version: 5, attendance_rule: "whole_event", fee_terms: null, agreements: {},
  sections: [{ key: "home_return", title: "Home return", enabled: true, items: [
    { id: "it1", label: "Put away tack", status: "open", assignee: null, evidence: null }] }] };
const result = { entry_id: "en1", rider_name: "Casey", horse_name: "Raven", division: "Jumping", version: 2,
  result: { outcome: "completed", source: { kind: "show_office_results", reference: "Signed sheet" }, faults: 0, placing: 1 },
  review: { feedback: "Steady round", next_steps: "Practice corners" }, published: null, published_is_current: false };
const results = { event_id: event.id, results: [result], note: "Actual results from a named source. Publishing makes them readable here; no notice is sent." };
let answers;
function open(section, staff = true) {
  mockUser = { id: "person", role: staff ? "trainer" : "rider", barn_id: "b1", minor_status: staff ? "adult" : "minor_13_to_17" };
  if (!staff) answers[base] = { ...event, can_manage: false, entries: undefined, my_entries: [entry] };
  return render(<MemoryRouter initialEntries={[base + "/" + section]}><Routes>
    <Route path={"/training-events/:eventId/" + section} element={<TrainingEventDutiesResults section={section} />} />
  </Routes></MemoryRouter>);
}
beforeEach(() => {
  jest.clearAllMocks();
  answers = { "/training-events/capabilities": { available: true, results: true }, [base]: event,
    [base + "/duties"]: duties, [base + "/results"]: results, "/staff-portal/staff-directory": [] };
  api.get.mockImplementation(async url => {
    if (!(url in answers)) throw Error("Unexpected read " + url);
    return { data: typeof answers[url] === "function" ? await answers[url]() : answers[url] };
  });
});

async function submitOnce(name, method, data, message) {
  const count = method.mock.calls.length;
  let finish;
  method.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  const button = screen.getByRole("button", { name });
  fireEvent.click(button); fireEvent.click(button);
  expect(button).toBeDisabled();
  expect(method).toHaveBeenCalledTimes(count + 1);
  expect(method.mock.calls[count][1].request_id).toMatch(/^[a-zA-Z0-9_-]{6,128}$/);
  await act(async () => finish({ data }));
  await waitFor(() => expect(screen.queryByText(message)).toHaveFocus());
  expect(method).toHaveBeenCalledTimes(count + 1);
}

test("FF-17-R011 a human-sourced actual result shows its review and requires deliberate publication", async () => {
  let finish;
  api.post.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  open("results");
  await screen.findByText("Signed sheet");
  expect(screen.queryByText(/Steady round/)).not.toBeNull();
  expect(screen.queryByText(/Practice corners/)).not.toBeNull();
  expect(api.post).not.toHaveBeenCalled();
  const start = screen.queryByRole("button", { name: "Publish result, feedback and next steps to rider and authorized family…" });
  expect(start).not.toBeNull();
  fireEvent.click(start);
  expect(api.post).not.toHaveBeenCalled();
  const preview = within(screen.getByRole("region", { name: "Publication preview" }));
  expect(preview.queryByText("The rider and authorized family can see the saved result, feedback and next steps for Casey · Raven · Jumping.")).not.toBeNull();
  expect(preview.queryByText("Signed sheet")).not.toBeNull();
  expect(preview.queryByText("Steady round")).not.toBeNull();
  expect(preview.queryByText("Practice corners")).not.toBeNull();
  expect(preview.queryByText("Published information cannot be unpublished.")).not.toBeNull();
  expect(preview.queryByRole("heading", { name: "Preview Before Publishing" })).not.toBeNull();
  const button = preview.getByRole("button", { name: "Confirm publishing result, feedback and next steps to rider and authorized family" });
  fireEvent.click(button); fireEvent.click(button);
  expect(button).toBeDisabled();
  expect(api.post).toHaveBeenCalledTimes(1);
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe(base + "/entries/en1/publish-result");
  expect(body.version).toBe(2);
  expect(body.request_id).toMatch(/^[a-zA-Z0-9_-]{6,128}$/);
  const saved = { ...results, results: [{ ...result, version: 3, published: { at: "2026-12-02T18:00:00Z", record_version: 2, public: { result: result.result, review: result.review } }, published_is_current: true }] };
  answers[base + "/results"] = saved;
  await act(async () => finish({ data: saved }));
  await waitFor(() => expect(document.activeElement?.textContent).toBe("Published. The rider and authorized family can see the result, feedback and next steps."));
  expect(api.post.mock.calls.map(call => call[0])).toEqual([base + "/entries/en1/publish-result"]);
  expect(api.put).not.toHaveBeenCalled();
  expect(api.patch).not.toHaveBeenCalled();
  expect(api.delete).not.toHaveBeenCalled();
});

test("FF-17-R011 the family's published copy has no staff editing, source inference or publish control", async () => {
  answers[base + "/results"] = { ...results, results: [{ entry_id: "en1", rider_name: "Casey", horse_name: "Raven", division: "Jumping",
    result: { ...result.result, source: null }, review: { feedback: "Shown to rider and authorized family", next_steps: "Corners" }, published_at: "2026-12-02T18:00:00Z",
    internal_note: "Unpublished follow-up" }] };
  open("results", false);
  await screen.findByText("Shown to rider and authorized family");
  expect(screen.queryByRole("button", { name: /^publish|^edit result|^record result|^edit review|^add review|^confirm publishing/i })).toBeNull();
  expect(screen.queryByText(/Unpublished follow-up/)).toBeNull();
  expect(screen.queryByText(/Source unavailable in this view/i)).not.toBeNull();
  expect(screen.queryByText(/Signed sheet|show office results|trainer observation/i)).toBeNull();
  for (const name of ["Result source", "Source reference", "Feedback", "Next steps"])
    expect(screen.queryByRole("textbox", { name })).toBeNull();
  expect(screen.queryByRole("combobox", { name: "Result source" })).toBeNull();
});

test("FF-17-R009 the minor's duties show their checklist without staff fee terms and family acceptance", async () => {
  answers[base + "/duties"] = { event_id: event.id, version: 3, attendance_rule: "sections",
    sections: [{ key: "home_return", title: "Home return" }], my_agreements: {}, my_duties: [
      { id: "it1", rider_id: "r1", section: "Home return", label: "Put away tack", status: "open" }],
    fee_terms: { reference: "Private agreed work fee", version: 4 } };
  open("duties", false);
  await screen.findByText("Put away tack");
  expect(screen.queryByText(/Private agreed work fee/)).toBeNull();
  expect(screen.queryByRole("button", { name: /^edit duty plan|^assign |^record attendance|^withdraw agreement|^save duty plan|accept.*fee/i })).toBeNull();
});

test("FF-17-R009 staff can omit a section while preserving its saved item IDs and changing the attendance rule", async () => {

  open("duties");
  fireEvent.click(await screen.findByRole("button", { name: "Edit duty plan" }));
  expect(screen.queryByLabelText("Work-fee terms reference")).toBeNull();
  fireEvent.click(screen.getByRole("checkbox", { name: "Include Home return" }));
  fireEvent.change(screen.getByLabelText("Attendance rule"), { target: { value: "none" } });
  await submitOnce("Save duty plan", api.put, { ...duties, version: 6, attendance_rule: "none", sections: [{ ...duties.sections[0], enabled: false }] }, "Duty plan saved.");
  await waitFor(() => expect(api.put).toHaveBeenCalledTimes(1));
  expect(api.put.mock.calls[0].slice(0,2)).toEqual([base + "/duties/plan", expect.objectContaining({
    version: 5, attendance_rule: "none", sections: [{ key: "home_return", title: "Home return", enabled: false, items: [{ id: "it1", label: "Put away tack" }] }]
  })]);
  expect(api.put.mock.calls[0][1]).not.toHaveProperty("fee_terms_reference");
});

test("FF-17-R009 staff record fee-free whole-event attendance, and cannot accept fee terms for families", async () => {

  open("duties");
  fireEvent.change(await screen.findByLabelText("Rider attending"), { target: { value: "r1" } });
  await submitOnce("Record attendance", api.post, { ...duties, version: 6, fee_terms: { reference: "Agreed hauling work", version: 2 } }, "Attendance recorded.");
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0].slice(0,2)).toEqual([base + "/duties/attendance", expect.objectContaining({ version: 5, rider_id: "r1", scope: "whole_event" })]);
  await waitFor(() => expect(screen.queryByText("Attendance recorded.")).toHaveFocus());
  expect(screen.queryByRole("button", { name: "Record attendance" })).toBeNull();
  expect(screen.queryByLabelText("Rider attending")).toBeNull();
  expect(screen.queryByText("The rider or their family accepts the work-fee terms on this page.", { exact: false })).not.toBeNull();
  expect(screen.queryByText("For a child, that is their guardian. For an adult rider, it is the rider or the account the barn bills for them, and a guardian who still pays for them. A rider whose guardian still agrees for them waits until they have taken over their own billing.", { exact: false })).not.toBeNull();
  expect(api.post.mock.calls[0][1]).not.toHaveProperty("fee_terms_version");
});

test("FF-17-R009 a family records the outcome of its own assigned duty with the returned version", async () => {
  const item = { id: "it1", rider_id: "r1", section: "Home return", label: "Put away tack", status: "open" };
  const view = { event_id: event.id, version: 6, attendance_rule: "sections", sections: [{ key: "home_return", title: "Home return" }],
    my_agreements: {}, my_duties: [item] };
  answers[base + "/duties"] = view;

  open("duties", false);
  fireEvent.click(await screen.findByRole("button", { name: "Record outcome for Put away tack" }));
  fireEvent.change(screen.getByLabelText("Outcome"), { target: { value: "not_done" } });
  fireEvent.change(screen.getByLabelText("Outcome note"), { target: { value: "Tack locker was closed" } });
  await submitOnce("Save outcome", api.post, { ...view, version: 7, my_duties: [{ ...item, status: "not_done" }] }, "Outcome saved.");
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0].slice(0,2)).toEqual([base + "/duties/items/it1/outcome", expect.objectContaining({
    version: 6, status: "not_done", evidence: "Tack locker was closed" })]);
});

test("FF-17-R011 staff record actual sourced numbers including zero and can review without publishing", async () => {
  answers[base + "/results"] = { ...results, results: [] };

  open("results");
  fireEvent.click(await screen.findByRole("button", { name: /Record result for Casey/ }));
  fireEvent.change(screen.getByLabelText("Result source"), { target: { value: "trainer_observed" } });
  fireEvent.change(screen.getByLabelText("Source reference"), { target: { value: "Observed at ring 2" } });
  fireEvent.change(screen.getByLabelText("Faults"), { target: { value: "0" } });
  await submitOnce("Save result", api.put, results, "Result saved.");
  await waitFor(() => expect(api.put).toHaveBeenCalledTimes(1));
  expect(api.put.mock.calls[0].slice(0,2)).toEqual([base + "/entries/en1/result", expect.objectContaining({ version: 0,
    outcome: "completed", faults: 0, score: null, source: { kind: "trainer_observed", reference: "Observed at ring 2" } })]);
  fireEvent.click(await screen.findByRole("button", { name: /Edit review for Casey/ }));
  fireEvent.change(screen.getByLabelText("Next steps"), { target: { value: "Work on corners" } });
  await submitOnce("Save review", api.put, { ...results, results: [{ ...result, version: 3, review: { ...result.review, next_steps: "Work on corners" } }] }, "Review saved.");
  await waitFor(() => expect(api.put).toHaveBeenCalledTimes(2));
  expect(api.put.mock.calls[1].slice(0,2)).toEqual([base + "/entries/en1/review", expect.objectContaining({ version: 2, next_steps: "Work on corners" })]);
  expect(api.post).not.toHaveBeenCalled();
});


test("FF-17-R009 staff assign a return item to an agreed rider and record what happened", async () => {
  const item = duties.sections[0].items[0];
  const assigned = { ...duties, version: 6, sections: [{ ...duties.sections[0], items: [{ ...item, assignee: { rider_id: "r1" } }] }] };
  answers[base + "/duties"] = { ...duties, agreements: { r1: { scope: "whole_event", sections: [], fee_terms_version: null } } };

  open("duties");
  await screen.findByText("Home return");
  fireEvent.click(await screen.findByRole("button", { name: "Assign Put away tack" }));
  fireEvent.change(screen.getByLabelText("Assignee"), { target: { value: "rider:r1" } });
  await submitOnce("Save assignment", api.post, assigned, "Assignment saved.");
  await waitFor(() => expect(screen.queryByText("Assignment saved.")).toHaveFocus());
  expect(api.post.mock.calls[0].slice(0,2)).toEqual([base + "/duties/items/it1/assign", expect.objectContaining({ version: 5, assignee: { rider_id: "r1" } })]);
  fireEvent.click(screen.getByRole("button", { name: "Record outcome for Put away tack" }));
  await submitOnce("Save outcome", api.post, { ...assigned, version: 7 }, "Outcome saved.");
  await waitFor(() => expect(screen.queryByText("Outcome saved.")).toHaveFocus());
  expect(api.post.mock.calls[1].slice(0,2)).toEqual([base + "/duties/items/it1/outcome", expect.objectContaining({ status: "done", version: 6 })]);
  expect(api.post).toHaveBeenCalledTimes(2);
});

test.each([["duties", "No duties are assigned to you or your riders."], ["results", "No published results are available."]])(
  "FF-17 %s distinguishes loading, failed read, retry and a confirmed empty family view", async (section, empty) => {
    let reject;
    answers[base + "/" + section] = () => new Promise((_yes, no) => { reject = no; });
    open(section, false);
    await waitFor(() => expect(typeof reject).toBe("function"));
    expect(screen.queryByText(/loading/i)).not.toBeNull();
    await act(async () => reject(new Error("offline")));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Try again" })).not.toBeNull());
    expect(screen.queryByText(empty)).toBeNull();
    answers[base + "/" + section] = section === "duties" ? { event_id: event.id, version: 0, attendance_rule: "none",
      sections: [], my_duties: [], my_agreements: {} } : { ...results, results: [] };
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.queryByText(empty)).not.toBeNull());
});

test.each([["duties", 403], ["results", 404], ["duties", 401], ["results", 401]])(
  "FF-17 %s handles a %s response without exposing notes or treating it as empty", async (section, status) => {
    answers[base + "/" + section] = () => Promise.reject({ response: { status, data: { detail: "PRIVATE EXPLANATION" } } });
    open(section, false);
    if (status === 401) await waitFor(() => expect(screen.queryByRole("link", { name: "Sign in again" })?.getAttribute("href")).toBe("/login"));
    else await waitFor(() => expect(screen.queryByText(/unavailable/i)).not.toBeNull());
    expect(screen.queryByText(/PRIVATE EXPLANATION|Put away tack|Signed sheet|No published results|No duties are assigned/i)).toBeNull();
});

test.each([["duties", { available: false, results: false }], ["results", { available: true, results: false }], ["results", { available: false, results: true }]])(
  "FF-17 direct %s URL respects the server switch %j before requesting the event", async (section, cap) => {
    answers["/training-events/capabilities"] = cap;
    open(section);
    await waitFor(() => expect(screen.queryByText(/unavailable/i)).not.toBeNull());
    expect(api.get.mock.calls.map(call => call[0])).toEqual(["/training-events/capabilities"]);
});

test.each([["Recorded", null, null, false], ["Reviewed", result.review, null, false], ["Published", result.review,
  { at: "2026-12-02T18:00:00Z", public: { result: result.result, review: result.review } }, true], ["Changes since publication", result.review,
  { at: "2026-12-02T18:00:00Z", public: { result: result.result, review: { ...result.review, next_steps: "Earlier steps" } } }, false]])(
  "FF-17-R011 %s is the actual returned publication state", async (status, review, published, current) => {
    answers[base + "/results"] = { ...results, results: [{ ...result, review, published, published_is_current: current }] };
    open("results");
    await screen.findByText("Signed sheet");
    expect(screen.queryByText(status, { exact: true })).not.toBeNull();
    expect(screen.queryByText(results.note)).not.toBeNull();
    expect(api.post).not.toHaveBeenCalled(); expect(api.put).not.toHaveBeenCalled();
});

test.each(["closed", "cancelled"])("FF-17-R009 %s event retains the open arrival, departure and full return checklist", async status => {
  const sections = [["Arrival", ["Check in with the show office", "Warm-up ready", "Ring call answered"]],
    ["Departure", ["Pack tack and equipment"]], ["Home return", ["Unload horses", "Feed and water", "Put away tack", "Clean out the trailer"]]]
    .map(([title, labels], idx) => ({ key: "s" + idx, title, enabled: true,
      items: labels.map((label,i) => ({ id: "it-" + idx + "-" + i, label, status: "open", assignee: null })) }));
  answers[base] = { ...event, status };
  answers[base + "/duties"] = { ...duties, sections };
  open("duties");
  await screen.findByText("Home return");
  for (const section of sections) for (const item of section.items) {
    const row = screen.queryByText(item.label, { exact: true })?.closest("li");
    expect(row?.textContent || "").toMatch(/open/i);
  }
  expect(api.post).not.toHaveBeenCalled();
});

test("FF-17-R009 an in-use plan refusal preserves the draft and explains which duties prevent omission", async () => {
  api.put.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "duty_in_use" } } } });
  open("duties");
  fireEvent.click(await screen.findByRole("button", { name: "Edit duty plan" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Include Home return" }));
  fireEvent.click(screen.getByRole("button", { name: "Save duty plan" }));
  await waitFor(() => expect(document.activeElement?.textContent).toBe("An assigned or recorded duty prevents this plan change. Review the duties in that section."));
  expect(screen.queryByRole("checkbox", { name: "Include Home return" })?.checked).toBe(false);
  expect(api.get.mock.calls.filter(([url]) => url === base + "/duties")).toHaveLength(1);
  expect(screen.queryByText("Duty plan saved.")).toBeNull();
  expect(api.put).toHaveBeenCalledTimes(1);
});

test("FF-17-R009 staff explicitly remove an open duty's assignment", async () => {
  const original = duties.sections[0];
  answers[base + "/duties"] = { ...duties, sections: [{ ...original,
    items: [{ ...original.items[0], assignee: { rider_id: "r1" } }] }] };
  open("duties");
  fireEvent.click(await screen.findByRole("button", { name: "Assign Put away tack" }));
  fireEvent.change(screen.getByLabelText("Assignee"), { target: { value: "" } });
  await submitOnce("Save assignment", api.post, { ...duties, version: 6 }, "Assignment saved.");
  expect(api.post.mock.calls[0].slice(0,2)).toEqual([base + "/duties/items/it1/assign", expect.objectContaining({ version: 5, assignee: null })]);
});

test("FF-17-R011 a planned ride has no actual result and cannot be published", async () => {
  answers[base] = { ...event, entries: [{ ...entry, ride_time: { at: "2026-12-02T08:00", source_version: "Planned sheet" } }] };
  answers[base + "/results"] = { ...results, results: [] };
  open("results");
  await screen.findByRole("button", { name: /record result for Casey/i });
  expect(screen.queryByText(/no actual results recorded/i)).not.toBeNull();
  expect(screen.queryByRole("button", { name: /^publish/i })).toBeNull();
  expect(screen.queryByText("Planned sheet")).toBeNull();
});

test.each(["duties", "results"])("FF-17 an ended sign-in while writing %s clears previously visible records", async section => {
  const method = section === "duties" ? api.put : api.post;
  method.mockRejectedValueOnce({ response: { status: 401 } });
  open(section);
  if (section === "duties") {
    await screen.findByText("Put away tack", { exact: true });
    fireEvent.click(screen.getByRole("button", { name: "Edit duty plan" }));
    fireEvent.click(screen.getByRole("button", { name: "Save duty plan" }));
  } else {
    await screen.findByText("Signed sheet");
    fireEvent.click(screen.getByRole("button", { name: "Publish result, feedback and next steps to rider and authorized family…" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm publishing result, feedback and next steps to rider and authorized family" }));
  }
  await waitFor(() => expect(screen.queryByRole("link", { name: "Sign in again" })?.getAttribute("href")).toBe("/login"));
  expect(screen.queryAllByText(/Put away tack|Signed sheet|Steady round|Practice corners|Spring clinic/)).toHaveLength(0);
});

test("FF-17-R011 a failed publication can be explicitly retried with the same request ID", async () => {
  const confirmed = { ...result, version: 3, published: { at: "2026-12-02T18:00:00Z", record_version: 2,
    public: { result: result.result, review: result.review } }, published_is_current: true };
  api.post.mockRejectedValueOnce(new Error("response lost")).mockResolvedValueOnce({ data: { ...results, results: [confirmed] } });
  open("results");
  fireEvent.click(await screen.findByRole("button", { name: "Publish result, feedback and next steps to rider and authorized family…" }));
  const publish = screen.getByRole("button", { name: "Confirm publishing result, feedback and next steps to rider and authorized family" });
  fireEvent.click(publish);
  await waitFor(() => expect(document.activeElement?.textContent).toBe("Publication is unconfirmed. The rider and authorized family may already be able to see this version."));
  expect(screen.queryByText("Published. The rider and authorized family can see the result, feedback and next steps.")).toBeNull();
  expect(screen.queryByRole("button", { name: "Cancel publication" })).toBeNull();
  const retry = await screen.findByRole("button", { name: "Retry this publication" });
  fireEvent.click(retry);
  await waitFor(() => expect(document.activeElement?.textContent).toBe("Published. The rider and authorized family can see the result, feedback and next steps."));
  expect(api.post.mock.calls.map(call => call[1].request_id)).toEqual([api.post.mock.calls[0][1].request_id, api.post.mock.calls[0][1].request_id]);
});

test("FF-17-R011 the same rider and horse in two divisions can record the chosen entry", async () => {
  answers[base] = { ...event, divisions: [...event.divisions, { id: "d2", name: "Pairs" }],
    entries: [entry, { ...entry, id: "en2", division_id: "d2" }] };
  answers[base + "/results"] = { ...results, results: [] };
  open("results");
  await screen.findByText("No actual results recorded.");
  const pairs = screen.queryByRole("button", { name: "Record result for Casey · Raven · Pairs" });
  expect(pairs?.textContent).toBe("Record result for Casey · Raven · Pairs");
  expect(screen.queryByRole("heading", { name: "Casey · Raven · Jumping" })).not.toBeNull();
  fireEvent.click(pairs);
  fireEvent.change(screen.getByLabelText("Result source"), { target: { value: "trainer_observed" } });
  fireEvent.change(screen.getByLabelText("Source reference"), { target: { value: "Pairs ring" } });
  await submitOnce("Save result", api.put, { ...results, results: [{ ...result, entry_id: "en2", division: "Pairs" }] }, "Result saved.");
  expect(api.put.mock.calls[0][0]).toBe(base + "/entries/en2/result");
});

test("FF-17-R011 a family response missing its publication stamp is refused before rendering", async () => {
  open("results", false);
  await waitFor(() => expect(screen.queryByRole("button", { name: "Try again" })?.textContent).toBe("Try again"));
  expect(screen.queryByText("Steady round")).toBeNull();
  expect(screen.queryByText("Signed sheet")).toBeNull();
});

test("FF-17-R009 family keeps only permitted agreement and duty fields and can distinguish duplicate section titles", async () => {
  const duty = { rider_id: "r1", section: "Jobs", status: "open", label: "Check feed", id: "duty-a" };
  const received = { event_id: event.id, version: 2, attendance_rule: "sections", fee_terms: { reference: "Private fee", version: 4 },
    sections: [{ key: "am", title: "Jobs" }, { key: "pm", title: "Jobs" }],
    my_agreements: { r1: { scope: "sections", sections: ["am"], fee_terms_version: 4, agreed_by_user_id: "other-adult" } },
    my_duties: [{ ...duty, evidence: "Staff-only note", assignee: { user_id: "internal" } }] };
  answers[base + "/duties"] = received;
  const { dutyFields } = require("../components/EventDuties");
  expect(dutyFields(received, { can_manage: false })).toEqual({
    event_id: event.id, version: 2, attendance_rule: "sections", sections: received.sections,
    my_agreements: { r1: { scope: "sections", sections: ["am"] } }, my_duties: [duty] });
  open("duties", false);
  await screen.findByRole("heading", { name: "Duties and attendance" });
  await waitFor(() => expect(screen.queryAllByText("Check feed", { exact: true })).toHaveLength(1));
  const headings = screen.getAllByRole("heading", { level: 2 }).map(h => h.textContent);
  expect(headings).toContain("Jobs (section 1 of 2)");
  expect(headings).toContain("Jobs (section 2 of 2)");
  expect(screen.queryByText("Casey · sections · Jobs (section 1 of 2)")).not.toBeNull();
  expect(screen.queryByText("Jobs (one of 2 sections with this name)")).not.toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Record outcome for Check feed" }));
  expect(screen.queryByLabelText("Outcome note")?.value).toBe("");
});

test("FF-17-R009 staff withdraw existing attendance with fees without accepting new terms", async () => {
  answers[base + "/duties"] = { ...duties, attendance_rule: "none", fee_terms: { version: 4, reference: "Agreed work" },
    agreements: { r1: { scope: "whole_event", sections: [], fee_terms_version: 3 } } };
  open("duties");
  await screen.findByText(/Agreed terms version 3/);
  expect(screen.queryByText("This plan does not require attendance agreements.")).not.toBeNull();
  expect(screen.queryByText("No attendance agreement")).toBeNull();
  expect(screen.queryByText(/Work-fee terms · Agreed work · Version 4/)).not.toBeNull();
  expect(screen.queryAllByText(/accepts? the work-fee terms|families cannot accept them/i)).toHaveLength(0);
  expect(screen.queryByText("Staff cannot record this agreement again after withdrawal.")).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Record attendance" })).toBeNull();
  await submitOnce("Withdraw agreement for Casey", api.post, { ...duties, version: 6 }, "Attendance withdrawn.");
  expect(api.post.mock.calls[0].slice(0,2)).toEqual([base + "/duties/attendance", {
    version: 5, rider_id: "r1", scope: "withdrawn", request_id: expect.any(String) }]);
});

test("FF-17-R009 duty plan names follow the accepted section and item lengths", async () => {
  open("duties");
  fireEvent.click(await screen.findByRole("button", { name: "Edit duty plan" }));
  expect(screen.queryByLabelText("Section title")?.maxLength).toBe(80);
  expect(screen.queryByLabelText("Duty 1")?.maxLength).toBe(120);
});

test("FF-17-R009 a malformed agreement remains retryable and does not expose its record", async () => {
  answers[base + "/duties"] = { event_id: event.id, version: 5, attendance_rule: "sections", sections: [], my_duties: [],
    my_agreements: { r1: null } };
  open("duties", false);
  await waitFor(() => expect(screen.queryByRole("button", { name: "Try again" })?.textContent).toBe("Try again"));
  expect(screen.queryByText(/No duties are assigned/)).toBeNull();
});

test("FF-17-R009 two agreements whose rider names are unavailable cannot be withdrawn by guessing the row", async () => {
  answers[base] = { ...event, status: "cancelled", entries: [] };
  const agreement = { scope: "whole_event", sections: [], fee_terms_version: null };
  answers[base + "/duties"] = { ...duties, agreements: { r1: agreement, r2: agreement } };
  open("duties");
  await screen.findByRole("heading", { name: "Attendance" });
  expect(screen.queryAllByRole("button", { name: /Withdraw agreement/ })).toHaveLength(0);
  expect(screen.queryAllByText(/Rider name unavailable/)).toHaveLength(2);
  expect(api.post).not.toHaveBeenCalled();
});

test.each([
  [null, "result"], [{ feedback: "Confirmed feedback", next_steps: null }, "result and feedback"],
  [{ feedback: null, next_steps: "Confirmed next steps" }, "result and next steps"],
])("FF-17-R011 publication describes only the saved contents (%j) and can be cancelled without a write", async (review, contents) => {
  answers[base + "/results"] = { ...results, results: [{ ...result, review }] };
  open("results");
  await screen.findByText("Signed sheet");
  const start = screen.queryByRole("button", { name: "Publish " + contents + " to rider and authorized family…" });
  expect(start).not.toBeNull();
  fireEvent.click(start);
  expect(screen.queryByRole("region", { name: "Publication preview" })).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Confirm publishing " + contents + " to rider and authorized family" })).not.toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Cancel publication" }));
  expect(screen.queryByRole("region", { name: "Publication preview" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Publish " + contents + " to rider and authorized family…" })).toHaveFocus();
  expect(api.post).not.toHaveBeenCalled();
});

test("FF-17-R011 a changed saved version requires a new preview before publishing, and an unsaved edit cannot be published", () => {
  const EventResults = require("../components/EventResults").default;
  const write = jest.fn();
  const screenFor = row => <EventResults event={event} data={{ ...results, results: [row] }} write={write} />;
  const page = render(screenFor(result));
  fireEvent.click(screen.getByRole("button", { name: /Edit review for Casey/ }));
  fireEvent.change(screen.getByLabelText("Feedback"), { target: { value: "Unsaved feedback" } });
  expect(screen.queryAllByRole("button", { name: /publish/i })).toHaveLength(0);
  fireEvent.click(screen.getByRole("button", { name: "Cancel edit" }));
  const start = screen.queryByRole("button", { name: "Publish result, feedback and next steps to rider and authorized family…" });
  expect(start).not.toBeNull();
  fireEvent.click(start);
  const updated = { ...result, version: 3, review: { feedback: "Updated saved feedback" } };
  page.rerender(screenFor(updated));
  expect(screen.queryByRole("region", { name: "Publication preview" })).toBeNull();
  expect(document.activeElement?.textContent).toBe("The saved result changed. Review the current version before publishing.");
  expect(screen.queryAllByRole("button", { name: /^confirm publishing/i })).toHaveLength(0);
  fireEvent.click(screen.getByRole("button", { name: "Publish result and feedback to rider and authorized family…" }));
  const preview = within(screen.getByRole("region", { name: "Publication preview" }));
  expect(preview.queryByText("Updated saved feedback")).not.toBeNull();
  expect(preview.queryByText(/Unsaved feedback|Practice corners/)).toBeNull();
  fireEvent.click(preview.getByRole("button", { name: "Confirm publishing result and feedback to rider and authorized family" }));
  expect(write.mock.calls[0]?.slice(0,3)).toEqual(["post", "/entries/en1/publish-result", { version: 3 }]);
});

test("FF-17-R009 a staff duty-plan edit preserves an existing fee reference without offering or sending a replacement", async () => {
  const stored = { ...duties, fee_terms: { reference: "Existing fee reference", version: 2 } };
  answers[base + "/duties"] = stored;
  open("duties");
  fireEvent.click(await screen.findByRole("button", { name: "Edit duty plan" }));
  expect(screen.queryByLabelText("Work-fee terms reference")).toBeNull();
  expect(screen.queryByText(/Work-fee terms · Existing fee reference · Version 2/)).not.toBeNull();
  await submitOnce("Save duty plan", api.put, { ...stored, version: 6 }, "Duty plan saved.");
  expect(api.put.mock.calls[0][1]).not.toHaveProperty("fee_terms_reference");
  expect(api.put.mock.calls[0][1]).not.toHaveProperty("fee_terms_version");
});

test("FF-17-R011 server validation uses a plain source-reference instruction and keeps the unsaved result", async () => {
  api.put.mockRejectedValueOnce({ response: { status: 422, data: { detail: "source.reference is required." } } });
  open("results");
  fireEvent.click(await screen.findByRole("button", { name: /Edit result for Casey/ }));
  fireEvent.click(screen.getByRole("button", { name: "Save result" }));
  await act(async () => {});
  expect(document.activeElement?.textContent).toBe("Enter the source reference.");
  expect(screen.queryByLabelText("Source reference")?.value).toBe("Signed sheet");
  expect(screen.queryByText("source.reference is required.")).toBeNull();
});

test("FF-17-R009 omitting a selected section clears it from the attendance draft and the next request", async () => {
  const kept = { key: "venue", title: "Venue", enabled: true, items: [] };
  const original = { ...duties, attendance_rule: "sections", sections: [...duties.sections, kept] };
  answers[base + "/duties"] = original;
  const revised = { ...original, version: 6, sections: [{ ...original.sections[0], enabled: false }, kept] };
  api.put.mockResolvedValue({ data: revised });
  api.post.mockResolvedValue({ data: { ...revised, version: 7 } });
  open("duties");
  fireEvent.change(await screen.findByLabelText("Rider attending"), { target: { value: "r1" } });
  fireEvent.change(screen.getByLabelText("Agreed attendance"), { target: { value: "sections" } });
  fireEvent.click(screen.getByRole("checkbox", { name: "Home return" }));
  fireEvent.click(screen.getByRole("button", { name: "Edit duty plan" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Include Home return" }));
  fireEvent.click(screen.getByRole("button", { name: "Save duty plan" }));
  await screen.findByText("Duty plan saved.");
  expect(screen.queryByRole("checkbox", { name: "Home return" })).toBeNull();
  const record = screen.getByRole("button", { name: "Record attendance" });
  expect(record.disabled).toBe(true);
  fireEvent.click(record);
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("checkbox", { name: "Venue" }));
  fireEvent.click(record);
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1]).toEqual({ rider_id: "r1", version: 6, scope: "sections",
    sections: ["venue"], request_id: expect.any(String) });
});

test("FF-17-R011 an already published result without the comparison flag does not claim changes or invite republication", async () => {
  const { published_is_current, ...saved } = result;
  answers[base + "/results"] = { ...results, results: [{ ...saved, published: { at: "2026-12-02T18:00:00Z", record_version: 2 } }] };
  open("results");
  await act(async () => {});
  const retry = screen.queryByRole("button", { name: "Try again" });
  expect(retry).not.toBeNull();
  expect(screen.queryByText("Changes since publication")).toBeNull();
  expect(screen.queryAllByRole("button", { name: /publish/i })).toHaveLength(0);
  answers[base + "/results"].results[0].published_is_current = true;
  fireEvent.click(retry);
  await act(async () => {});
  expect(screen.queryByText("Published")).not.toBeNull();
  expect(screen.queryByText("Signed sheet")).not.toBeNull();
});

test.each([null, " ", "Rider"])("FF-17-R011 the result's withheld rider name (%p) leaves records readable and blocks publication", async name => {
  answers[base + "/results"] = { ...results, results: [{ ...result, rider_name: name }] };
  open("results");
  await screen.findByText("Signed sheet");
  expect(screen.queryAllByRole("button", { name: /^publish/i })).toHaveLength(0);
  expect(screen.queryByText("Publication is unavailable because the recipient cannot be identified from this result.")).not.toBeNull();
  expect(screen.queryByText(/Casey/)).toBeNull();
});

test("FF-17-R011 two matching names identify the exact rider and entry in each publication preview", async () => {
  answers[base] = { ...event, entries: [entry, { ...entry, rider_id: "r2", id: "en2" }] };
  const rows = [result, { ...result, entry_id: "en2" }].map((row, i) => ({ ...row, rider_id: "r" + (i + 1) }));
  answers[base + "/results"] = { ...results, results: rows };
  open("results");
  await screen.findAllByText("Signed sheet");
  const names = ["Casey (rider 1 of 2) · Raven · Jumping", "Casey (rider 2 of 2) · Raven · Jumping"];
  expect(screen.getAllByText("Signed sheet").map(sheet => sheet.closest('[role="region"]').getAttribute("aria-label"))).toEqual(names);
  for (const [index, name] of names.entries()) {
    const card = screen.queryByRole("region", { name });
    expect(card).not.toBeNull();
    fireEvent.click(within(card).getByRole("button", { name: "Publish result, feedback and next steps to rider and authorized family…" }));
    const preview = within(card).getByRole("region", { name: "Publication preview" });
    expect(within(preview).queryByText("The rider and authorized family can see the saved result, feedback and next steps for " + name + ".")).not.toBeNull();
    expect(preview.textContent).not.toContain(names[1 - index]);
    expect(card.textContent).not.toMatch(/\b(?:r1|r2|en1|en2)\b/);
    fireEvent.click(within(preview).getByRole("button", { name: "Cancel publication" }));
  }
  expect(api.post).not.toHaveBeenCalled();
});

test.each([false, true])("FF-17-R011 a committed publication with a lost response recovers the frozen version, including after a later draft (%s)", async laterDraft => {
  const frozen = { result: result.result, review: result.review };
  const committed = { ...result, version: laterDraft ? 4 : 3, published: { at: "2026-12-02T18:00:00Z", record_version: 2, public: frozen },
    published_is_current: !laterDraft, review: laterDraft ? { feedback: "Later private edit", next_steps: null } : result.review };
  api.post.mockImplementationOnce(async () => {
    answers[base + "/results"] = { ...results, results: [committed] };
    throw Error("Lost response after commit");
  });
  open("results");
  await screen.findByText("Signed sheet");
  fireEvent.click(screen.getByRole("button", { name: "Publish result, feedback and next steps to rider and authorized family…" }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm publishing result, feedback and next steps to rider and authorized family" }));
  await act(async () => {});
  expect(api.get.mock.calls.filter(([url]) => url === base + "/results")).toHaveLength(2);
  expect(document.activeElement?.textContent).toBe("Published. The rider and authorized family can see the result, feedback and next steps.");
  expect(screen.queryByText(laterDraft ? "Changes since publication" : "Published")).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Cancel publication" })).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("FF-17-R011 an unreadable reconciliation keeps publication unconfirmed until the saved copy can be verified", async () => {
  api.post.mockImplementationOnce(async () => {
    answers[base + "/results"] = { results: "unreadable" };
    throw Error("Response lost");
  });
  open("results");
  await screen.findByText("Signed sheet");
  fireEvent.click(screen.getByRole("button", { name: "Publish result, feedback and next steps to rider and authorized family…" }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm publishing result, feedback and next steps to rider and authorized family" }));
  await act(async () => {});
  expect(screen.queryByText("Publication is unconfirmed. The rider and authorized family may already be able to see this version.")).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Try again" })).not.toBeNull();
  expect(screen.queryAllByText(/^(Reviewed|Recorded|Published)$/)).toHaveLength(0);
  expect(screen.queryByRole("button", { name: "Cancel publication" })).toBeNull();
  answers[base + "/results"] = { ...results, results: [{ ...result, version: 3, published_is_current: true,
    published: { at: "2026-12-02T18:00:00Z", record_version: 2, public: { result: result.result, review: result.review } } }] };
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await act(async () => {});
  expect(document.activeElement?.textContent).toBe("Published. The rider and authorized family can see the result, feedback and next steps.");
  expect(api.post).toHaveBeenCalledTimes(1);
});

test.each([2, 3])("FF-17-R011 a different frozen snapshot at version %s cannot confirm or replay the earlier publication", async version => {
  api.post.mockImplementationOnce(async () => {
    answers[base + "/results"] = { ...results, results: [{ ...result, version: 4, published_is_current: false,
      published: { at: "2026-12-02T18:00:00Z", record_version: version, public: { result: result.result,
        review: { feedback: "Different feedback", next_steps: null } } } }] };
    throw Error("Response lost");
  });
  open("results");
  await screen.findByText("Signed sheet");
  fireEvent.click(screen.getByRole("button", { name: "Publish result, feedback and next steps to rider and authorized family…" }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm publishing result, feedback and next steps to rider and authorized family" }));
  await act(async () => {});
  expect(document.activeElement?.textContent).toBe("This result changed. Publication of the version you submitted could not be verified. Review the current result.");
  expect(screen.queryByText("Published. The rider and authorized family can see the result, feedback and next steps.")).toBeNull();
  expect(screen.queryByRole("button", { name: "Retry this publication" })).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("FF-17-R011 matching recipient names without usable rider identifiers do not offer publication", async () => {
  answers[base] = { ...event, entries: [entry, { ...entry, id: "en2" }] };
  answers[base + "/results"] = { ...results, results: [{ ...result, rider_id: " " }, { ...result, entry_id: "en2", rider_id: null }] };
  open("results");
  await screen.findAllByText("Signed sheet");
  expect(screen.queryAllByRole("button", { name: /^publish/i })).toHaveLength(0);
  expect(screen.queryAllByText("Publication is unavailable because the recipient cannot be identified from this result.")).toHaveLength(2);
});

test.each(["older view", "incomplete receipt"])("FF-17-R011 a %s cannot resolve or replay an uncertain newer publication", async kind => {
  const uncertain = kind === "older view" ? { ...result, version: 1 } : { ...result, version: 3, published_is_current: true,
    published: { at: "2026-12-02T18:00:00Z", record_version: 2 } };
  api.post.mockImplementationOnce(async () => { answers[base + "/results"] = { ...results, results: [uncertain] }; throw Error("Lost"); });
  open("results");
  await screen.findByText("Signed sheet");
  fireEvent.click(screen.getByRole("button", { name: "Publish result, feedback and next steps to rider and authorized family…" }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm publishing result, feedback and next steps to rider and authorized family" }));
  await act(async () => {});
  expect(screen.queryByText("Publication is unconfirmed. The rider and authorized family may already be able to see this version.")).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Retry this publication" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Check current status" })).not.toBeNull();
  expect(screen.queryAllByText(/^(Reviewed|Recorded|Published)$/)).toHaveLength(0);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("FF-17-R011 another result's open draft and a publication preview cannot interrupt each other", async () => {
  const robin = { ...entry, id: "en2", rider_id: "r2", rider_name: "Robin", horse_name: "Willow" };
  answers[base] = { ...event, entries: [entry, robin] };
  answers[base + "/results"] = { ...results, results: [result,
    { ...result, entry_id: robin.id, rider_id: robin.rider_id, rider_name: robin.rider_name, horse_name: robin.horse_name }] };
  open("results");
  const first = within(await screen.findByRole("region", { name: "Casey · Raven · Jumping" }));
  const other = within(screen.getByRole("region", { name: "Robin · Willow · Jumping" }));
  fireEvent.click(first.getByRole("button", { name: /edit review for Casey/i }));
  fireEvent.change(first.getByLabelText("Feedback"), { target: { value: "Keep this private draft" } });
  const publication = other.getByRole("button", { name: /^publish/i });
  expect(publication.disabled).toBe(true);
  fireEvent.click(publication);
  expect(screen.queryByRole("region", { name: "Publication preview" })).toBeNull();
  expect(first.queryByLabelText("Feedback")?.value).toBe("Keep this private draft");
  expect(screen.queryByText("Save or cancel the open edits before publishing a result.")).not.toBeNull();
  fireEvent.click(first.getByRole("button", { name: "Cancel edit" }));
  expect(publication.disabled).toBe(false);
  fireEvent.click(publication);
  const edit = first.getByRole("button", { name: /edit review for Casey/i });
  expect(edit.disabled).toBe(true);
  expect(first.getByRole("button", { name: /edit result for Casey/i }).disabled).toBe(true);
  expect(first.getByRole("button", { name: /^publish/i }).disabled).toBe(true);
  fireEvent.click(edit);
  expect(first.queryByLabelText("Feedback")).toBeNull();
  expect(screen.queryByText("Confirm or cancel the open publication before editing another result.")).not.toBeNull();
  fireEvent.click(other.getByRole("button", { name: "Cancel publication" }));
  expect(edit.disabled).toBe(false);
  fireEvent.click(edit);
  expect(first.queryByLabelText("Feedback")?.value).toBe(result.review.feedback);
  expect(api.post).not.toHaveBeenCalled();
});

test.each([false, true])("FF-17-R011 a result-only frozen copy with both review fields null confirms after response loss=%s", async lost => {
  const noReview = { ...result, review: null };
  answers[base + "/results"] = { ...results, results: [noReview] };
  const recorded = { ...results, results: [{ ...noReview, version: 3, published_is_current: true,
    published: { at: "2026-12-02T18:00:00Z", record_version: 2, public: {
      result: noReview.result, review: { feedback: null, next_steps: null },
    } } }] };
  api.post.mockImplementationOnce(async () => {
    answers[base + "/results"] = recorded;
    if (lost) throw Error("Lost response after commit");
    return { data: recorded };
  });
  open("results");
  fireEvent.click(await screen.findByRole("button", { name: "Publish result to rider and authorized family…" }));
  const preview = within(screen.getByRole("region", { name: "Publication preview" }));
  expect(preview.queryByText("Signed sheet")).not.toBeNull();
  expect(preview.queryAllByRole("heading", { name: /Feedback|Next Steps/ })).toHaveLength(0);
  fireEvent.click(preview.getByRole("button", { name: "Confirm publishing result to rider and authorized family" }));
  await act(async () => {});
  expect(document.activeElement?.textContent).toBe("Published. The rider and authorized family can see the result.");
  expect(screen.queryByText("Published")).not.toBeNull();
  expect(api.get.mock.calls.filter(([url]) => url === base + "/results")).toHaveLength(lost ? 2 : 1);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test.each([null, {}, { feedback: null }])("FF-17-R011 a result-only receipt with incomplete review %j stays unconfirmed", async review => {
  const noReview = { ...result, review: null };
  answers[base + "/results"] = { ...results, results: [noReview] };
  api.post.mockImplementationOnce(async () => {
    answers[base + "/results"] = { ...results, results: [{ ...noReview, version: 3, published_is_current: true,
      published: { at: "2026-12-02T18:00:00Z", record_version: 2, public: { result: noReview.result, review } } }] };
    throw Error("Lost response after commit");
  });
  open("results");
  fireEvent.click(await screen.findByRole("button", { name: "Publish result to rider and authorized family…" }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm publishing result to rider and authorized family" }));
  await act(async () => {});
  expect(screen.queryByText("Publication is unconfirmed. The rider and authorized family may already be able to see this version.")).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Check current status" })).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Retry this publication" })).toBeNull();
  expect(screen.queryByText("Published")).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
});

const familyTerms = { event_id: event.id, version: 3, attendance_rule: "whole_event", sections: [{ key: "am", title: "Arrival" }], my_duties: [],
  my_agreements: {}, fee_terms: { reference: "Grooming at shows: $40/day", version: 2 }, fee_terms_withheld: false,
  my_riders: { r1: { may_read_fee_terms: true, may_sign: true } } };

test("FF-17-R009 a guardian accepts the work-fee terms on the event page and sees the version they agreed to", async () => {
  answers[base + "/duties"] = familyTerms;
  open("duties", false);
  await screen.findByText("Work-fee terms · Grooming at shows: $40/day · Version 2");
  fireEvent.click(screen.getByRole("checkbox", { name: "I have read the work-fee terms, version 2, and agree to them for Casey." }));
  await submitOnce("Agree for Casey", api.post, { ...familyTerms, version: 4,
    my_agreements: { r1: { scope: "whole_event", sections: [], fee_terms_version: 2 } } }, "Attendance agreed for Casey.");
  expect(api.post.mock.calls[0].slice(0, 2)).toEqual([base + "/duties/attendance", expect.objectContaining({
    version: 3, rider_id: "r1", scope: "whole_event", fee_terms_version: 2 })]);
  expect(screen.queryByText("Casey · whole event · Agreed terms version 2")).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Agree for Casey" })).toBeNull();
});

test("FF-17-R009 terms that changed while a guardian read them are shown again before they can agree", async () => {
  answers[base + "/duties"] = familyTerms;
  open("duties", false);
  fireEvent.click(await screen.findByRole("checkbox", { name: /version 2, and agree/ }));
  answers[base + "/duties"] = { ...familyTerms, version: 4, fee_terms: { reference: "Grooming at shows: $60/day", version: 3 } };
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "duties_changed" } } } });
  fireEvent.click(screen.getByRole("button", { name: "Agree for Casey" }));
  await screen.findByText("Work-fee terms · Grooming at shows: $60/day · Version 3");
  expect(screen.getByRole("checkbox", { name: /version 3, and agree/ })).not.toBeChecked();
  expect(screen.getByRole("button", { name: "Agree for Casey" })).toBeDisabled();
});
