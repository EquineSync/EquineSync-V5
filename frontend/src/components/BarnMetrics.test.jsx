import React from "react";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, fmtDate: v => String(v || "").slice(0, 10) }));
import { api } from "../lib/api";
import BarnMetrics from "./BarnMetrics";
// What the real routes returned: backend/tests/test_barn_metrics_screen_contract.py keeps this file true.
import routes from "./__fixtures__/barn_metric_routes.json";

const COACHING = "trainer.coaching_time", TURNOUT = "facility.turnout_intervals", SETUP = "adoption.barn_setup_progress";
const CAPACITY = "facility.capacity_snapshot";
const clone = value => JSON.parse(JSON.stringify(value));
const refused = status => ({ response: { status } });
function wire(answers = {}) {
  const table = { "/analytics/metrics": routes.listed, [`/analytics/metrics/${COACHING}`]: routes.coaching, [`/analytics/metrics/${TURNOUT}`]: routes.turnout, [`/analytics/metrics/${SETUP}`]: routes.setup, [`/analytics/metrics/${CAPACITY}`]: routes.capacity, ...answers };
  api.get.mockImplementation(url => {
    const answer = typeof table[url] === "function" ? table[url]() : table[url];
    return answer === undefined || answer.response ? Promise.reject(answer || refused(404)) : Promise.resolve({ data: clone(answer) });
  });
}
const show = async () => { await act(async () => { render(<BarnMetrics />); }); };
const row = (box, name) => within(box).getByText(name).closest("li");
const cell = (item, title) => within(item).getByText(title).nextSibling.textContent;

beforeEach(() => jest.resetAllMocks());

test("coaching shows hours and names, and actual time reads as not recorded, never zero", async () => {
  wire();
  await show();
  const sam = row(screen.getByTestId("metric-coaching"), "Sam Rivers");
  expect(cell(sam, "Booked lesson time")).toBe("2 h 15 min");
  expect(cell(sam, "Actual time")).toBe("Not recorded");
  expect(screen.getByTestId(`metric-${COACHING}`)).toHaveTextContent("Booked time covers lessons marked complete, and is not time worked.");
});

test("an id with no name is never shown raw", async () => {
  wire();
  await show();
  const box = screen.getByTestId("metric-coaching");
  expect(within(box).getByText("Someone no longer listed")).toBeInTheDocument();
  expect(box).not.toHaveTextContent("gone-1");
});

test("a recorded zero is a zero and a missing value is not", async () => {
  wire();
  await show();
  const box = screen.getByTestId("metric-turnout");
  const halo = row(box, "Halo"), mercury = row(box, "Mercury");
  expect(cell(halo, "Turnout time")).toBe("3 h");
  expect(cell(halo, "Out now")).toBe("0");
  expect(cell(mercury, "Turnout time")).toBe("Not recorded");
  expect(cell(mercury, "Out now")).toBe("1");
});

test("an empty barn says nothing was recorded, in every measure", async () => {
  wire({ [`/analytics/metrics/${COACHING}`]: routes.coaching_empty, [`/analytics/metrics/${TURNOUT}`]: routes.turnout_empty, [`/analytics/metrics/${SETUP}`]: routes.setup_empty });
  await show();
  expect(screen.getByTestId(`metric-${COACHING}`)).toHaveTextContent("Nothing was recorded in this period.");
  expect(screen.getByTestId(`metric-${TURNOUT}`)).toHaveTextContent("Nothing was recorded in this period.");
  expect(screen.getByTestId("metric-setup-confirmed")).toHaveTextContent("Confirmed complete: not recorded.");
  expect(screen.queryByTestId("metric-setup")).toBeNull();
});

test("setup keeps what people marked apart from what is confirmed", async () => {
  wire();
  await show();
  expect(screen.getByTestId("metric-setup-confirmed")).toHaveTextContent("Confirmed complete: 0 of 1 person with setup progress.");
  const box = screen.getByTestId("metric-setup");
  expect(cell(row(box, "Barn Profile"), "Marked done")).toBe("1");
  expect(cell(row(box, "Locations"), "Not marked")).toBe("1");
  expect(screen.getByTestId(`metric-${SETUP}`)).toHaveTextContent("Each step below is what people marked for themselves.");
});

test("setup says who can confirm, so a finished barn doesn't read as a manager's unfinished step", async () => {
  wire();
  await show();
  expect(screen.getByTestId(`metric-${SETUP}`)).toHaveTextContent("Only a barn owner or admin can confirm setup, so a manager can't complete this count.");
});

test("a partial coaching read says so", async () => {
  wire({ [`/analytics/metrics/${COACHING}`]: { ...routes.coaching, complete: false, capped: true, skipped_records: 2, unattributed_sessions: 1 } });
  await show();
  const notes = within(screen.getByTestId(`metric-${COACHING}`)).getByTestId("metric-notes");
  expect(notes).toHaveTextContent("Only part of this period could be read, so these totals may be low.");
  expect(notes).toHaveTextContent("2 records could not be read and are not counted.");
  expect(notes).toHaveTextContent("1 session names no trainer and is not counted.");
});

test("a partial turnout read says so", async () => {
  wire({ [`/analytics/metrics/${TURNOUT}`]: { ...routes.turnout, complete: false, unidentified_intervals: 2, undated_intervals: 1 } });
  await show();
  const notes = within(screen.getByTestId(`metric-${TURNOUT}`)).getByTestId("metric-notes");
  expect(notes).toHaveTextContent("2 records name no horse and are not counted.");
  expect(notes).toHaveTextContent("1 record has no time that can be read and is not counted.");
});

test("setup says who it can't count", async () => {
  wire({ [`/analytics/metrics/${SETUP}`]: { ...routes.setup, without_progress_record: 2, unattributable_multi_barn: 1 } });
  await show();
  const notes = within(screen.getByTestId(`metric-${SETUP}`)).getByTestId("metric-notes");
  expect(notes).toHaveTextContent("2 people have no setup progress yet.");
  expect(notes).toHaveTextContent("1 person has a place at another barn, now or in the past, so their progress can't be counted here.");
});

test("a complete read has no notes", async () => {
  wire();
  await show();
  expect(within(screen.getByTestId(`metric-${COACHING}`)).queryByTestId("metric-notes")).toBeNull();
});

test("one measure failing leaves the others, and it can be retried", async () => {
  let reads = 0;
  wire({ [`/analytics/metrics/${TURNOUT}`]: () => { reads += 1; return reads === 1 ? refused(500) : routes.turnout; } });
  await show();
  const box = screen.getByTestId(`metric-${TURNOUT}`);
  expect(within(box).getByRole("alert")).toHaveTextContent("This measure could not be loaded.");
  expect(screen.getByTestId("metric-coaching")).toBeInTheDocument();
  await act(async () => { fireEvent.click(within(box).getByRole("button", { name: "Try again" })); });
  expect(screen.getByTestId("metric-turnout")).toBeInTheDocument();
  expect(within(box).queryByRole("alert")).toBeNull();
});

test("a measure the list leaves out isn't shown or read", async () => {
  wire({ "/analytics/metrics": { metrics: routes.listed.metrics.filter(m => m.id === SETUP) } });
  await show();
  expect(screen.getByTestId(`metric-${SETUP}`)).toBeInTheDocument();
  expect(screen.queryByTestId(`metric-${COACHING}`)).toBeNull();
  expect(api.get).not.toHaveBeenCalledWith(`/analytics/metrics/${COACHING}`);
});

test("a measure this screen doesn't know says so, by its contract title, and reads nothing", async () => {
  wire({ "/analytics/metrics": { metrics: [{ ...routes.listed.metrics[0], id: "new.measure", title: "A new measure" }] }, "/analytics/metrics/new.measure": routes.setup });
  await show();
  expect(screen.getByTestId("metric-new.measure")).toHaveTextContent("A new measure");
  expect(screen.getByTestId("metric-new.measure")).toHaveTextContent("This measure can't be shown here yet.");
  expect(api.get).not.toHaveBeenCalledWith("/analytics/metrics/new.measure");
});

test("a horse the records can't place reads as unclear, never as not out", async () => {
  wire({ [`/analytics/metrics/${TURNOUT}`]: { ...routes.turnout, unresolved_now: { h1: 1 } } });
  await show();
  const box = screen.getByTestId("metric-turnout");
  expect(cell(row(box, "Halo"), "Out now")).toBe("Unclear");
  expect(cell(row(box, "Mercury"), "Out now")).toBe("1");
});

test("a turnout total that leaves records out says so", async () => {
  const turnout = clone(routes.turnout);
  turnout.unknown_intervals.h1.value = 1;
  wire({ [`/analytics/metrics/${TURNOUT}`]: turnout });
  await show();
  expect(within(screen.getByTestId(`metric-${TURNOUT}`)).getByTestId("metric-notes")).toHaveTextContent("Turnout time leaves out conflicting and incomplete records");
});

test("nothing recorded isn't claimed when records exist but couldn't be counted", async () => {
  wire({ [`/analytics/metrics/${COACHING}`]: { ...routes.coaching_empty, unattributed_sessions: 3 }, [`/analytics/metrics/${TURNOUT}`]: { ...routes.turnout_empty, undated_intervals: 2 } });
  await show();
  expect(screen.queryByText("Nothing was recorded in this period.")).toBeNull();
  expect(screen.getByTestId(`metric-${COACHING}`)).toHaveTextContent("3 sessions name no trainer and are not counted.");
  expect(screen.getByTestId(`metric-${TURNOUT}`)).toHaveTextContent("2 records have no time that can be read and are not counted.");
});

test("marks it can't read are said, not dropped", async () => {
  const setup = clone(routes.setup);
  setup.self_reported_steps.barn.value.other = 1;
  wire({ [`/analytics/metrics/${SETUP}`]: setup });
  await show();
  expect(within(screen.getByTestId(`metric-${SETUP}`)).getByTestId("metric-notes")).toHaveTextContent("1 mark could not be read and is not shown.");
});

test("a measure switched off since the list was read goes away, with no retry that can't work", async () => {
  wire({ [`/analytics/metrics/${TURNOUT}`]: refused(404) });
  await show();
  expect(screen.queryByTestId(`metric-${TURNOUT}`)).toBeNull();
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
});

test("a long list starts short and can be opened", async () => {
  const turnout = clone(routes.turnout);
  const ids = Array.from({ length: 12 }, (_, i) => `h-${i}`);
  ["turnout_minutes", "ongoing_turnouts", "conflicting_intervals", "unknown_intervals"].forEach(name => { turnout[name] = Object.fromEntries(ids.map(id => [id, { value: 1, fact_kind: "recorded" }])); });
  turnout.names = Object.fromEntries(ids.map(id => [id, `Horse ${id}`]));
  wire({ [`/analytics/metrics/${TURNOUT}`]: turnout });
  await show();
  const box = screen.getByTestId("metric-turnout");
  expect(box.querySelectorAll("li")).toHaveLength(8);
  fireEvent.click(screen.getByRole("button", { name: "Show all 12" }));
  expect(box.querySelectorAll("li")).toHaveLength(12);
  expect(screen.getByRole("button", { name: "Show fewer" })).toBeInTheDocument();   // the button stays, so focus isn't lost
});

test("the section has a real heading, and the page's Refresh reads it again", async () => {
  wire();
  const view = render(<BarnMetrics refresh={0} />);
  await act(async () => {});
  expect(screen.getByRole("region", { name: "Barn measures" })).toBeInTheDocument();
  const lists = () => api.get.mock.calls.filter(([url]) => url === "/analytics/metrics").length;
  const before = lists();
  await act(async () => { view.rerender(<BarnMetrics refresh={1} />); });
  expect(lists()).toBe(before + 1);   // the list too: a measure switched on since appears
});

test("a failed list can be tried again", async () => {
  let reads = 0;
  wire({ "/analytics/metrics": () => { reads += 1; return reads === 1 ? refused(500) : routes.listed; } });
  await show();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Try again" })); });
  expect(screen.getByTestId("barn-metrics")).toBeInTheDocument();
});

test("nothing listed shows nothing, and a failed list says so", async () => {
  wire({ "/analytics/metrics": { metrics: [] } });
  await show();
  expect(screen.queryByTestId("barn-metrics")).toBeNull();
  jest.resetAllMocks();
  document.body.innerHTML = "";
  wire({ "/analytics/metrics": refused(500) });
  await show();
  expect(screen.getByRole("alert")).toHaveTextContent("Barn measures could not be loaded.");
});

// FF-37-R003 capacity, from what the real route returned (backend/tests/test_barn_metrics_screen_contract.py).
test("capacity shows each kind of place, and a total it can't make says why instead of a number", async () => {
  wire();
  await show();
  const box = screen.getByTestId("metric-capacity");
  const stalls = row(box, "Stalls"), paddocks = row(box, "Paddocks");
  expect(cell(stalls, "Usable capacity")).toBe("2");
  expect(cell(stalls, "Taken")).toBe("100%");
  expect(cell(stalls, "Horses in")).toBe("1");
  expect(cell(stalls, "Held")).toBe("1");
  expect(cell(paddocks, "Usable capacity")).toBe("Unknown: 1 place has no capacity set");
  expect(cell(paddocks, "Taken")).toBe("Not shown: capacity unknown");
  expect(cell(paddocks, "Horses in")).toBe("0");
  expect(screen.getByTestId(`metric-${CAPACITY}`)).toHaveTextContent("Where horses live, not turnout.");
  expect(screen.getByTestId(`metric-${CAPACITY}`)).toHaveTextContent("(America/Chicago)");
  expect(within(screen.getByTestId(`metric-${CAPACITY}`)).queryByTestId("metric-notes")).toBeNull();
});

test("capacity with no places set up says where to add them, and never shows a zero total", async () => {
  wire({ [`/analytics/metrics/${CAPACITY}`]: routes.capacity_empty });
  await show();
  const card = screen.getByTestId(`metric-${CAPACITY}`);
  expect(card).toHaveTextContent("No places are set up yet. Add them on Stalls & Locations.");
  expect(within(card).queryByTestId("metric-capacity")).toBeNull();
});

test("capacity says which stays it could not count, and which places are out of use", async () => {
  const partial = clone(routes.capacity);
  Object.assign(partial, { complete: false, unplaced_assignments: 2, unidentified_assignments: 1,
    assignments_on_unavailable_places: 1, unavailable_places: 3 });
  wire({ [`/analytics/metrics/${CAPACITY}`]: partial });
  await show();
  const notes = within(screen.getByTestId(`metric-${CAPACITY}`)).getByTestId("metric-notes");
  expect(notes).toHaveTextContent("2 stays aren't counted: each names a place that isn't set up.");
  expect(notes).toHaveTextContent("1 stay names no horse, so it is counted as one horse.");
  expect(notes).toHaveTextContent("1 stay isn't counted: it's on a place marked unavailable.");
  expect(notes).toHaveTextContent("3 places are unavailable and not counted as capacity.");
});

test("a kind with no usable place says so, not unknown", async () => {
  const none = clone(routes.capacity);
  none.places_without_capacity.paddock.value = 0;
  wire({ [`/analytics/metrics/${CAPACITY}`]: none });
  await show();
  const paddocks = row(screen.getByTestId("metric-capacity"), "Paddocks");
  expect(cell(paddocks, "Usable capacity")).toBe("No usable places");
  expect(cell(paddocks, "Taken")).toBe("No usable places");          // not "capacity unknown" beside it
});

test("a nearly full kind never reads as 100%", async () => {
  const nearly = clone(routes.capacity);
  nearly.occupancy_rate.stall.value = 0.9975;
  wire({ [`/analytics/metrics/${CAPACITY}`]: nearly });
  await show();
  expect(cell(row(screen.getByTestId("metric-capacity"), "Stalls"), "Taken")).toBe("99%");
});

// Review 1 (FF-37-R003).
test("horses beyond a place's capacity are said apart, and that place counts as full", async () => {
  const over = clone(routes.capacity);
  over.over_capacity = { stall: { value: 1, fact_kind: "recorded" }, paddock: { value: 0, fact_kind: "recorded" } };
  wire({ [`/analytics/metrics/${CAPACITY}`]: over });
  await show();
  const notes = within(screen.getByTestId(`metric-${CAPACITY}`)).getByTestId("metric-notes");
  expect(notes).toHaveTextContent("1 horse is over capacity. A place counts as full, never more.");
  over.over_capacity.stall.value = 2;                                  // two in one kind, one in another: the total of
  over.over_capacity.paddock.value = 1;                                // horses (3), never the count of kinds (2)
  wire({ [`/analytics/metrics/${CAPACITY}`]: over });
  cleanup();
  await show();
  const total = within(screen.getByTestId(`metric-${CAPACITY}`)).getByTestId("metric-notes");
  expect(total).toHaveTextContent("3 horses are over capacity. A place counts as full, never more.");
  expect(total).not.toHaveTextContent("Taken");                       // a kind's Taken may itself be "Not shown"
});

test("the date is the barn's date, in the barn's zone, whatever the viewer's clock says", async () => {
  const late = clone(routes.capacity);
  Object.assign(late, { as_of: "2026-11-16T03:30:00+00:00", time_zone: "America/Chicago" });   // Nov 15 in Chicago
  wire({ [`/analytics/metrics/${CAPACITY}`]: late });
  await show();
  const card = screen.getByTestId(`metric-${CAPACITY}`);
  expect(card).toHaveTextContent("as of Nov 15, 2026 (America/Chicago)");
  const ahead = clone(routes.capacity);   // Nov 16 on Kiritimati, Nov 15 in UTC and in Chicago: only the barn's zone gives it
  Object.assign(ahead, { as_of: "2026-11-15T12:00:00+00:00", time_zone: "Pacific/Kiritimati" });
  wire({ [`/analytics/metrics/${CAPACITY}`]: ahead });
  cleanup();
  await show();
  expect(screen.getByTestId(`metric-${CAPACITY}`)).toHaveTextContent("as of Nov 16, 2026 (Pacific/Kiritimati)");
});

test("a share taken is rounded down, never up", async () => {
  const share = clone(routes.capacity);
  share.occupancy_rate.stall.value = 0.29;
  wire({ [`/analytics/metrics/${CAPACITY}`]: share });
  await show();
  expect(cell(row(screen.getByTestId("metric-capacity"), "Stalls"), "Taken")).toBe("29%");
});

// Review 2 (FF-37-R003): the words for counts and places.
test("capacity columns say capacity, and the notes count places and stays in the plural too", async () => {
  const many = clone(routes.capacity);
  Object.assign(many, { complete: false, unplaced_assignments: 1, unidentified_assignments: 2,
    assignments_on_unavailable_places: 2, unavailable_places: 1 });
  many.places_without_capacity.paddock.value = 2;
  wire({ [`/analytics/metrics/${CAPACITY}`]: many });
  await show();
  const card = screen.getByTestId(`metric-${CAPACITY}`);
  const paddocks = row(screen.getByTestId("metric-capacity"), "Paddocks");
  expect(cell(paddocks, "Usable capacity")).toBe("Unknown: 2 places have no capacity set");
  expect(within(paddocks).getByText("Restricted or quarantined capacity")).toBeInTheDocument();
  expect(within(card).queryByText("Usable places")).toBeNull();
  const notes = within(card).getByTestId("metric-notes");
  expect(notes).toHaveTextContent("1 stay isn't counted: it names a place that isn't set up.");
  expect(notes).toHaveTextContent("2 stays name no horse, so each is counted as one horse.");
  // Two stays may be on one unavailable place: the stays' note never counts places.
  expect(notes).toHaveTextContent("2 stays aren't counted: each is on a place marked unavailable.");
  expect(notes).toHaveTextContent("1 place is unavailable and not counted as capacity.");
  expect(card).toHaveTextContent("A hold counts as taken; planned placements don't.");
  expect(card).not.toHaveTextContent("A place held");
  // A hold on a restricted place is in that column too, so its title says held as well as in.
  expect(within(paddocks).getByText("Horses in or held in restricted or quarantined places")).toBeInTheDocument();
  expect(within(card).queryByText("Horses in restricted places")).toBeNull();
  expect(within(card).queryByText("Horses in or held in restricted places")).toBeNull();   // quarantined counts too
});

test("each kind of place is named and listed in name order", async () => {
  const kinds = clone(routes.capacity);
  for (const series of Object.keys(kinds)) {
    if (kinds[series] && typeof kinds[series] === "object" && kinds[series].stall) {
      for (const kind of ["pasture", "area", "barn"]) kinds[series][kind] = clone(kinds[series].stall);
    }
  }
  wire({ [`/analytics/metrics/${CAPACITY}`]: kinds });
  await show();
  const names = within(screen.getByTestId("metric-capacity")).getAllByRole("listitem").map(li => li.querySelector("div").textContent);
  // By name, not by id: "area" sorts before "barn", but "Barns" before "Other areas".
  expect(names).toEqual(["Barns", "Other areas", "Paddocks", "Pastures", "Stalls"]);
});

// Review 4 (FF-37-R003): each column shows its own series.
test("each column shows its own series", async () => {
  const distinct = clone(routes.capacity);
  const set = (series, value) => { distinct[series].stall = { value, fact_kind: "recorded" }; };
  set("usable_capacity", 40);
  set("occupancy_rate", 0.5);
  set("occupied", 11);
  set("held", 7);
  set("restricted_capacity", 6);
  set("in_restricted_places", 3);
  wire({ [`/analytics/metrics/${CAPACITY}`]: distinct });
  await show();
  const stalls = row(screen.getByTestId("metric-capacity"), "Stalls");
  expect(cell(stalls, "Usable capacity")).toBe("40");
  expect(cell(stalls, "Taken")).toBe("50%");
  expect(cell(stalls, "Horses in")).toBe("11");
  expect(cell(stalls, "Held")).toBe("7");
  expect(cell(stalls, "Restricted or quarantined capacity")).toBe("6");
  expect(cell(stalls, "Horses in or held in restricted or quarantined places")).toBe("3");
});

// Review 10 (FF-37-R003): when the horse index couldn't be read, the counts may count a horse twice, and say so.
test("a horse index that couldn't be read is said", async () => {
  const unread = clone(routes.capacity);
  unread.horse_index_unreadable = true;
  unread.complete = false;
  wire({ [`/analytics/metrics/${CAPACITY}`]: unread });
  await show();
  const notes = within(screen.getByTestId(`metric-${CAPACITY}`)).getByTestId("metric-notes");
  expect(notes).toHaveTextContent("Some horse records can't be read, so a horse may be counted twice.");
});

test("the unreadable-index note isn't shown where no horse is counted", async () => {
  const empty = clone(routes.capacity);
  empty.horse_index_unreadable = true;
  for (const kind of Object.keys(empty.occupied)) {
    empty.occupied[kind] = { value: 0, fact_kind: "recorded" };
    empty.held[kind] = { value: 0, fact_kind: "recorded" };
    empty.in_restricted_places[kind] = { value: 0, fact_kind: "recorded" };
  }
  wire({ [`/analytics/metrics/${CAPACITY}`]: empty });
  await show();
  expect(within(screen.getByTestId(`metric-${CAPACITY}`)).queryByText(/counted twice/)).toBeNull();
});

// Review 12 (FF-37-R003): the note counts held and restricted horses too, and reads a route with no places.
test("the unreadable-index note counts horses held or in restricted places too", async () => {
  const held = clone(routes.capacity);
  held.horse_index_unreadable = true;
  for (const kind of Object.keys(held.occupied)) {
    held.occupied[kind] = { value: 0, fact_kind: "recorded" };
    held.in_restricted_places[kind] = { value: 0, fact_kind: "recorded" };
    held.held[kind] = { value: 0, fact_kind: "recorded" };
  }
  const kind = Object.keys(held.held)[0];
  held.held[kind] = { value: 1, fact_kind: "recorded" };
  wire({ [`/analytics/metrics/${CAPACITY}`]: held });
  await show();
  expect(within(screen.getByTestId(`metric-${CAPACITY}`)).getByTestId("metric-notes"))
    .toHaveTextContent("Some horse records can't be read, so a horse may be counted twice.");
  held.held[kind] = { value: 0, fact_kind: "recorded" };
  held.in_restricted_places[kind] = { value: 1, fact_kind: "recorded" };
  wire({ [`/analytics/metrics/${CAPACITY}`]: held });
  cleanup();
  await show();
  expect(within(screen.getByTestId(`metric-${CAPACITY}`)).getByTestId("metric-notes"))
    .toHaveTextContent("counted twice");
});

test("a route with no places and an unreadable index shows no note and doesn't fail", async () => {
  wire({ [`/analytics/metrics/${CAPACITY}`]: { ...clone(routes.capacity_empty), horse_index_unreadable: true } });
  await show();
  expect(within(screen.getByTestId(`metric-${CAPACITY}`)).queryByText(/counted twice/)).toBeNull();
});
