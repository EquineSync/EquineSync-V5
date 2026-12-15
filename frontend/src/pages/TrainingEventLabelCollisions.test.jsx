import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import TrainingEventDutiesResults from "./TrainingEventDutiesResults";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "trainer", role: "trainer", barn_id: "barn" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), put: jest.fn(), post: jest.fn() } }));

const base = "/training-events/open-show";
const whole = { scope: "whole_event", sections: [] };
const display = text => text.trim().replace(/\s+/g, " ");
const key = text => display(text).toLowerCase();
const entryFor = (name, index) => ({ id: "opaque-entry-" + index, rider_id: "opaque-rider-" + index,
  rider_name: name, horse_name: null, division_id: "open", state: "entered" });

function open(section, entries, { agreements = {}, divisions = [{ id: "open", name: "Open" }] } = {}) {
  const event = { id: "open-show", title: "Open show", status: "open", can_manage: true, entries, divisions };
  const reads = {
    "/training-events/capabilities": { available: true, results: true },
    "/staff-portal/staff-directory": [],
    [base]: event,
    [base + "/duties"]: { event_id: event.id, version: 3, attendance_rule: "whole_event", fee_terms: null, sections: [], agreements },
    [base + "/results"]: { event_id: event.id, results: [] },
  };
  api.get.mockImplementation(async path => {
    if (!(path in reads)) throw Error("Unexpected read " + path);
    return { data: reads[path] };
  });
  return render(<MemoryRouter initialEntries={[base + "/" + section]}><Routes>
    <Route path={"/training-events/:eventId/" + section} element={<TrainingEventDutiesResults section={section} />} />
  </Routes></MemoryRouter>);
}

beforeEach(() => jest.resetAllMocks());

test.each([
  ["names", ["Casey", "  casey  ", " Casey  (rider 1 of 2) ", "CASEY (RIDER 2 OF 2)",
    "Casey (rider 1 of 2) (rider 1 of 2)", "Casey (rider 1 of 2) (2)", "Morgan Lee"]],
  ["placeholders", [" \t ", "Rider", " Rider   1 of 2 ", "RIDER 2 OF 2",
    "Rider 1 of 2 (rider 1 of 2)", "Rider 2 of 2 (2)", "Morgan Lee"]],
])("FF-17-R009 staff choices reserve literal %s and remain unique when another rider has a generated name", async (_kind, names) => {
  const entries = names.map(entryFor);
  const agreements = { [entries[0].rider_id]: whole, [entries[2].rider_id]: whole };
  const readChoices = async () => {
    const select = await screen.findByLabelText("Rider attending");
    return Array.from(select.options).filter(option => option.value);
  };
  const page = open("duties", entries, { agreements });
  const options = await readChoices();
  expect(options.map(option => option.value)).toEqual(entries.map(entry => entry.rider_id));
  const labels = options.map(option => option.textContent);
  expect(new Set(labels.map(key)).size).toBe(entries.length);
  expect(labels.slice(2)).toEqual(names.slice(2).map(display));
  const reserved = new Set(names.map(name => key(name) || "rider"));
  expect(labels.slice(0, 2).filter(label => reserved.has(key(label)))).toEqual([]);
  expect(labels.join(" ")).not.toContain("opaque-");
  const withdraw = screen.queryAllByRole("button", { name: /^Withdraw agreement for / });
  expect(withdraw.map(button => button.textContent)).toEqual([labels[0], labels[2]].map(label => "Withdraw agreement for " + label));

  // A future rider may literally be named whatever the UI used to resolve the first collision.
  page.unmount();
  const expanded = [...entries, entryFor(labels[0], entries.length)];
  const reopened = open("duties", expanded);
  const next = (await readChoices()).map(option => option.textContent);
  expect(next[next.length - 1]).toBe(labels[0]);
  expect(new Set(next.map(key)).size).toBe(expanded.length);
  expect(next.slice(2, -1)).toEqual(labels.slice(2));
  reopened.unmount();
  open("duties", expanded);
  expect((await readChoices()).map(option => option.textContent)).toEqual(next);
});

test("FF-17-R009 an unplaced rider's literal label is reserved before filtering staff attendance choices", async () => {
  const entries = ["Casey", "Casey", "Casey (rider 1 of 2)"].map(entryFor);
  entries[2].state = "interested";
  open("duties", entries);
  const select = await screen.findByLabelText("Rider attending");
  const options = Array.from(select.options).filter(option => option.value);
  expect(options.map(option => option.value)).toEqual(entries.slice(0, 2).map(entry => entry.rider_id));
  expect(options.map(option => key(option.textContent))).not.toContain(key(entries[2].rider_name));
});

test("FF-17-R011 colliding entry labels preserve literal class names and record the selected horse's entry", async () => {
  const names = ["Open", "Open (entry 1 of 2)", "OPEN (ENTRY 2 OF 2)", "Open (entry 1 of 2) (entry 1 of 2)", "Novice"];
  const divisions = names.map((name, i) => ({ id: "division-" + i, name }));
  // Two different horses named Raven enter Open with the same rider. Entry ordinals must also avoid real class names.
  const entries = [0, 0, 1, 2, 3, 4].map((division, i) => ({
    ...entryFor("Harper", i), rider_id: "opaque-rider-harper", horse_id: "opaque-horse-" + i,
    horse_name: "Raven", division_id: divisions[division].id,
  }));
  open("results", entries, { divisions });
  await screen.findByText("No actual results recorded.");
  const prefix = "Record result for ";
  const actions = screen.queryAllByRole("button", { name: /^Record result for / });
  const namesOnScreen = actions.map(button => button.textContent.slice(prefix.length));
  expect(namesOnScreen).toHaveLength(entries.length);
  expect(new Set(namesOnScreen.map(key)).size).toBe(entries.length);
  expect(namesOnScreen.slice(2)).toEqual(names.slice(1).map(name => "Harper · Raven · " + name));
  expect(namesOnScreen.join(" ")).not.toContain("opaque-");
  const second = entries[1];
  const result = { outcome: "completed", source: { kind: "trainer_observed", reference: "Second Raven's sheet" } };
  api.put.mockResolvedValueOnce({ data: { event_id: "open-show", results: [{ entry_id: second.id, rider_id: second.rider_id,
    rider_name: "Harper", horse_name: "Raven", division: "Open", version: 1, result }] } });
  const name = namesOnScreen[1];
  const card = screen.getByRole("region", { name });
  fireEvent.click(within(card).getByRole("button", { name: prefix + name }));
  fireEvent.change(within(card).getByLabelText("Result source"), { target: { value: result.source.kind } });
  fireEvent.change(within(card).getByLabelText("Source reference"), { target: { value: result.source.reference } });
  fireEvent.click(within(card).getByRole("button", { name: "Save result" }));
  await waitFor(() => expect(document.activeElement?.textContent).toBe("Result saved."));
  expect(api.put.mock.calls.map(([url, body]) => [url, body.version])).toEqual([[base + "/entries/" + second.id + "/result", 0]]);
  expect(within(screen.getByRole("region", { name })).queryByText(result.source.reference)).not.toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});
