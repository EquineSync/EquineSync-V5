import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { api } from "../lib/api";
import TrainingEventDutiesResults from "./TrainingEventDutiesResults";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "trainer", role: "trainer", barn_id: "barn" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn(), put: jest.fn() } }));

const base = "/training-events/spring";
const agreement = { scope: "whole_event", sections: [] };
const item = { id: "pack", label: "Pack the tack", status: "open", assignee: null, evidence: null };
const section = { key: "packing", enabled: true, title: "Packing", items: [item] };
const score = { outcome: "completed", source: { kind: "trainer_observed", reference: "Signed sheet" } };
const first = "opaque-rider-a";
const second = "opaque-rider-b";

function fixture(names, agreements = {}) {
  const entries = names.map((rider_name, index) => ({ id: "opaque-entry-" + index,
    rider_id: [first, second][index], rider_name, state: "entered", horse_name: null, division_id: "eq" }));
  const event = { id: "spring", title: "Spring show", status: "closed", can_manage: true,
    entries, divisions: [{ id: "eq", name: "Equitation" }] };
  const duties = { event_id: event.id, version: 3, attendance_rule: "sections", agreements, sections: [section] };
  const results = { event_id: event.id, results: [] };
  const reads = { [base]: event, [base + "/duties"]: duties, [base + "/results"]: results,
    "/training-events/capabilities": { available: true, results: true }, "/staff-portal/staff-directory": [] };
  api.get.mockImplementation(async path => {
    if (!(path in reads)) throw Error("Unexpected read " + path);
    return { data: reads[path] };
  });
  return { entries, duties, results };
}

function open(section) {
  return render(<MemoryRouter initialEntries={[base + "/" + section]}><Routes>
    <Route path={"/training-events/:eventId/" + section} element={<TrainingEventDutiesResults section={section} />} />
  </Routes></MemoryRouter>);
}

function recording(entry, name = entry.rider_name) {
  return { entry_id: entry.id, rider_id: entry.rider_id, rider_name: name, division: "Equitation",
    version: 1, result: score, published: null, published_is_current: false };
}

beforeEach(() => jest.resetAllMocks());

describe.each([
  ["two named riders", ["Casey", "Casey"], ["Casey (rider 1 of 2)", "Casey (rider 2 of 2)"]],
  ["two placeholder names", ["Rider", "Rider"], ["Rider 1 of 2", "Rider 2 of 2"]],
])("%s", (_description, names, labels) => {
  test("FF-17-R009 Rider attending uses distinct visible labels and records the selected person", async () => {
    const { duties } = fixture(names);
    api.post.mockResolvedValueOnce({ data: { ...duties, version: 4, agreements: { [second]: agreement } } });
    open("duties");
    const select = await screen.findByLabelText("Rider attending");
    expect(Array.from(select.options, option => option.textContent)).toEqual(["Choose rider", ...labels]);
    fireEvent.change(select, { target: { value: within(select).getByRole("option", { name: labels[1] }).value } });
    fireEvent.click(screen.getByRole("button", { name: "Record attendance" }));
    await waitFor(() => expect(document.activeElement?.textContent).toBe("Attendance recorded."));
    expect(api.post.mock.calls.map(([url, body]) => [url, body.rider_id])).toEqual([[base + "/duties/attendance", second]]);
  });

  test.each([true, false])("FF-17-R009 Assignee retains roster labels when both riders qualify (%s)", async both => {
    const { duties } = fixture(names, both ? { [first]: agreement, [second]: agreement } : { [second]: agreement });
    api.post.mockResolvedValueOnce({ data: { ...duties, version: 4,
      sections: [{ ...section, items: [{ ...item, assignee: { rider_id: second } }] }] } });
    open("duties");
    fireEvent.click(await screen.findByRole("button", { name: "Assign Pack the tack" }));
    const select = screen.getByLabelText("Assignee");
    const expected = (both ? labels : [labels[1]]).map(label => label + " · rider");
    expect(Array.from(select.options, option => option.textContent)).toEqual(["Unassigned", ...expected]);
    fireEvent.change(select, { target: { value: within(select).getByRole("option", { name: labels[1] + " · rider" }).value } });
    fireEvent.click(screen.getByRole("button", { name: "Save assignment" }));
    await waitFor(() => expect(document.activeElement?.textContent).toBe("Assignment saved."));
    expect(api.post.mock.calls.map(([url, body]) => [url, body.assignee])).toEqual([[base + "/duties/items/pack/assign", { rider_id: second }]]);
  });

  test.each([true, false])("FF-17-R009 Withdraw agreement retains roster labels when both agreements exist (%s)", async both => {
    const { duties } = fixture(names, both ? { [first]: agreement, [second]: agreement } : { [second]: agreement });
    api.post.mockResolvedValueOnce({ data: { ...duties, version: 4, agreements: both ? { [first]: agreement } : {} } });
    open("duties");
    await screen.findByLabelText("Rider attending");
    const buttons = screen.queryAllByRole("button", { name: /^Withdraw agreement for / });
    expect(buttons.map(button => button.textContent)).toEqual((both ? labels : [labels[1]]).map(label => "Withdraw agreement for " + label));
    fireEvent.click(screen.getByRole("button", { name: "Withdraw agreement for " + labels[1] }));
    await waitFor(() => expect(document.activeElement?.textContent).toBe("Attendance withdrawn."));
    expect(api.post.mock.calls.map(([url, body]) => [url, body.rider_id, body.scope])).toEqual([[base + "/duties/attendance", second, "withdrawn"]]);
  });

  test.each([false, true])("FF-17-R011 entry-only result buttons retain roster labels when the first rider has a result (%s)", async recorded => {
    const { entries, results } = fixture(names);
    if (recorded) results.results.push(recording(entries[0]));
    api.put.mockResolvedValueOnce({ data: { ...results, results: [...results.results, recording(entries[1])] } });
    open("results");
    await screen.findByText(recorded ? "Signed sheet" : "No actual results recorded.");
    const prefix = "Record result for ";
    const cardLabels = labels.map(label => label + " · Equitation");
    const buttons = screen.queryAllByRole("button", { name: /^Record result for / });
    expect(buttons.map(button => button.textContent)).toEqual((recorded ? [cardLabels[1]] : cardLabels).map(label => prefix + label));
    if (recorded && names[0] === "Casey") {
      expect(screen.queryByRole("region", { name: cardLabels[0] })).not.toBeNull();
    }
    fireEvent.click(screen.getByRole("button", { name: prefix + cardLabels[1] }));
    fireEvent.change(screen.getByLabelText("Result source"), { target: { value: score.source.kind } });
    fireEvent.change(screen.getByLabelText("Source reference"), { target: { value: score.source.reference } });
    fireEvent.click(screen.getByRole("button", { name: "Save result" }));
    await waitFor(() => expect(document.activeElement?.textContent).toBe("Result saved."));
    expect(api.put.mock.calls.map(([url, body]) => [url, body.version])).toEqual([[base + "/entries/" + entries[1].id + "/result", 0]]);
  });
});

test("FF-17-R009 roster normalization recognizes spacing and case without counting one rider's second entry twice", async () => {
  const { entries } = fixture(["Casey Rae", "  casey   rae "]);
  entries.push({ ...entries[0], id: "another-division-entry", division_id: "other" });
  open("duties");
  const select = await screen.findByLabelText("Rider attending");
  expect(Array.from(select.options, option => option.textContent.toLowerCase())).toEqual([
    "choose rider", "casey rae (rider 1 of 2)", "casey rae (rider 2 of 2)",
  ]);
});

test("FF-17-R011 the only stored result keeps the second Casey's roster identity in its card and publication preview", async () => {
  const { entries, results } = fixture(["Casey", "Casey"]);
  entries[0].state = "waitlisted";
  results.results.push(recording(entries[1]));
  open("results");
  await screen.findByText("Signed sheet");
  const name = "Casey (rider 2 of 2) · Equitation";
  const region = screen.queryByRole("region", { name });
  expect(region).not.toBeNull();
  expect(screen.queryAllByRole("button", { name: /^Record result for / })).toHaveLength(0);
  fireEvent.click(within(region).getByRole("button", { name: /^Publish result to rider/ }));
  expect(within(region).queryByText("The rider and authorized family can see the saved result for " + name + ".")).not.toBeNull();
  expect(region.textContent).not.toMatch(/opaque-rider|opaque-entry/);
  expect(api.post).not.toHaveBeenCalled();
});

test.each([null, " ", "Rider"])("FF-17-R011 a result's withheld name (%p) still blocks publication in a roster with competing names", async name => {
  const { entries, results } = fixture(["Casey", "Casey"]);
  results.results.push(recording(entries[1], name));
  open("results");
  await screen.findByText("Signed sheet");
  const record = screen.getByText("Signed sheet").closest('[role="region"]');
  expect(record.textContent).not.toMatch(/Casey|opaque-rider|opaque-entry/);
  expect(within(record).queryByText("Publication is unavailable because the recipient cannot be identified from this result.")).not.toBeNull();
  expect(screen.queryAllByRole("button", { name: /^Publish / })).toHaveLength(0);
  expect(api.post).not.toHaveBeenCalled();
});
