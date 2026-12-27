import React from "react";
import { act, fireEvent, getNodeText, render, screen, within } from "@testing-library/react";
import { computeAccessibleDescription, computeAccessibleName } from "dom-accessibility-api";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { TrainingEventDetail, TrainingEventsList } from "./TrainingEvents";
import TrainingEventTravel from "./TrainingEventTravel";
import EventEstimates from "../components/EventEstimates";
import { api } from "../lib/api";
import { resetTrainingEventsAvailable } from "../lib/trainingEventsCapability";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({
  ...jest.requireActual("../lib/api"),
  api: { get: jest.fn(), post: jest.fn() },
}));

const home = "/training-events";
const eventPath = home + "/winter";
const allocations = eventPath + "/shared-allocations";
const start = "2026-12-04";
const end = "2026-12-05";
const adaEntries = [{ id: "en2", version: 1 }, { id: "en3", version: 1 }];
const ozEntries = [{ id: "en1", version: 1 }];
const event = {
  id: "winter", title: "Winter Show", start_date: start, end_date: end, status: "closed",
  divisions: [], sections: [], entered_total: 3, can_manage: true,
  entries: [
    { ...ozEntries[0], state: "entered", rider_id: "r_other", rider_name: "Oz" },
    ...adaEntries.map(row => ({ ...row, state: "entered", rider_id: "r_adult", rider_name: "Ada" })),
    { id: "en4", version: 1, state: "waitlisted", rider_id: "r_teen", rider_name: "Tia" },
  ],
};
const methods = {
  days: { label: "Inclusive days", inputs: {
    r_adult: { start_date: start, end_date: end }, r_other: { start_date: end, end_date: end },
  }, cents: [6667, 3334], amounts: ["$66.67", "$33.34"], remainder: ["r_other"] },
  fixed: { label: "Fixed amounts", inputs: { r_adult: { cents: 5500 }, r_other: { cents: 4501 } },
    cents: [5500, 4501], amounts: ["$55.00", "$45.01"], remainder: [] },
  percentages: { label: "Percentages", inputs: { r_adult: { basis_points: 2500 }, r_other: { basis_points: 7500 } },
    cents: [2500, 7501], amounts: ["$25.00", "$75.01"], remainder: ["r_other"] },
};

const split = (method, lineId) => ({
  line_id: lineId, label: "Shared hauling", currency: "USD", total_cents: 10001, prior_allocation_id: null,
  method, inputs: methods[method].inputs, preview_version: "winter-" + method,
  rounding_rule: method === "fixed" ? "exact_cents" : "largest_remainder_then_rider_id",
  remainder_recipients: methods[method].remainder,
  // The API can return rows in a different order from the cent rule.
  rows: [
    { rider_id: "r_other", rider_name: "Oz", entries: ozEntries, cents: methods[method].cents[1] },
    { rider_id: "r_adult", rider_name: "Ada", entries: adaEntries, cents: methods[method].cents[0] },
  ],
});

const allocationParties = [
  { rider_id: "r_adult", rider_name: "Ada", entry_ids: adaEntries.map(entry => entry.id) },
  { rider_id: "r_other", rider_name: "Oz", entry_ids: ozEntries.map(entry => entry.id) },
];

let saved;
let savedRevision;
let enabled;
let currentEvent;
let currentParties;
beforeEach(() => {
  jest.resetAllMocks();
  resetTrainingEventsAvailable();
  mockUser = { id: "trainer_tc", barn_id: "barn_tc", role: "trainer", minor_status: "adult" };
  saved = null;
  savedRevision = null;
  enabled = true;
  currentEvent = event;
  currentParties = allocationParties;
  api.get.mockImplementation(async url => {
    if (url === home + "/capabilities") return { data: { available: true } };
    if (url === home) return { data: { items: [event] } };
    if (url === "/training-event-templates") return { data: { items: [] } };
    if (url === eventPath) return { data: currentEvent };
    if (url === eventPath + "/documents") return { data: { requirements: [], entries: [], can_review: true } };
    if (url === eventPath + "/estimate") return { data: {
      event_id: event.id, version: 1, estimate_version: "ordinary-estimate",
      label: "Estimate only: not an invoice, a charge or a promised price.",
      items: [{ id: "estimate-line", kind: "hauling", label: "Hauling estimate", basis: "shared", amount_cents: 10001 }],
      parties: {}, can_preview_shared_allocation: enabled,
      ...(enabled && {
        shared_allocation_parties: currentParties,
        shared_allocations: [savedRevision, saved].filter(Boolean).map(({ id, version, label }) => ({ id, version, label })),
      }),
    } };
    if (savedRevision && url === allocations + "/" + savedRevision.id) return { data: { receipt: savedRevision, withdrawals: [] } };
    if (saved && url === allocations + "/" + saved.id) return { data: {
      receipt: saved, withdrawals: [{
        rider_id: "r_other", approved_cents: 3334, status: "unresolved",
        entry_id: "en1", entry_version: 2, withdrawn_at: "2026-12-05T16:00:00+00:00", accepted_term: null,
      }],
    } };
    throw Error("Unexpected read " + url);
  });
  api.post.mockImplementation(async (url, body) => {
    if (url !== allocations + "/preview") throw Error("Unexpected write " + url);
    return { data: split(body.method, body.line_id) };
  });
});

function renderEventRoutes(path = home) {
  return render(<MemoryRouter initialEntries={[path]}><Routes>
    <Route path={home} element={<TrainingEventsList />} />
    <Route path={home + "/:eventId"} element={<TrainingEventDetail />} />
    <Route path={home + "/:eventId/costs"} element={<TrainingEventTravel section="costs" />} />
  </Routes></MemoryRouter>);
}

async function openCostScreen() {
  const mounted = renderEventRoutes();
  fireEvent.click(await screen.findByRole("link", { name: "Winter Show" }));
  fireEvent.click(await screen.findByRole("link", { name: "Event cost estimates" }));
  await screen.findByRole("heading", { name: "Event cost estimates" });
  await screen.findByText(/Hauling estimate/);
  return mounted;
}

const change = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

async function showPreview(method) {
  fireEvent.click(await screen.findByRole("button", { name: "Preview Shared Allocation" }));
  change("Line label", "Shared hauling");
  change("Amount in dollars", "100.01");
  change("Split method", method);
  if (method === "days") {
    change("Ada start date", start);
    change("Ada end date", end);
    change("Oz start date", end);
    change("Oz end date", end);
  } else if (method === "fixed") {
    change("Ada fixed amount", "55.00");
    change("Oz fixed amount", "45.01");
  } else {
    change("Ada percentage", "25");
    change("Oz percentage", "75");
  }
  fireEvent.click(screen.getByRole("button", { name: "Calculate Preview" }));
  const shown = await screen.findByRole("region", { name: "Shared allocation preview" });
  expect(within(shown).getByText("Shared hauling")).toBeVisible();
  expect(within(shown).getByText(methods[method].label)).toBeVisible();
  expect(within(shown).getByText(/Total.*\$100\.01/)).toBeVisible();
  const table = within(within(shown).getByRole("table"));
  const shareColumn = table.getByRole("columnheader", { name: "Share (USD)", exact: true }).cellIndex;
  const [adaAmount, ozAmount] = methods[method].amounts;
  for (const [name, amount] of [["Ada (r_adult)", adaAmount], ["Oz (r_other)", ozAmount]]) {
    const rowHeader = table.getByRole("rowheader", { name, exact: true });
    const shareCell = rowHeader.closest("tr").cells[shareColumn];
    expect(shareCell).toBeVisible();
    expect(getNodeText(shareCell)).toBe(amount);
  }
  expect(within(shown).queryByRole("row", { name: /Tia/ })).toBeNull();
  if (method === "days") {
    expect(within(shown).getByRole("row", { name: /Ada.*2 days/ })).toBeVisible();
    expect(within(shown).getByRole("row", { name: /Oz.*1 day/ })).toBeVisible();
    expect(within(shown).getByRole("row", { name: /Ada.*(?:2026-12-04|Dec(?:ember)? 4).*?(?:2026-12-05|Dec(?:ember)? 5)/i })).toBeVisible();
    expect(within(shown).getByRole("row", { name: /Oz.*(?:2026-12-05|Dec(?:ember)? 5)/i })).toBeVisible();
  } else if (method === "percentages") {
    expect(within(shown).getByRole("row", { name: /Ada.*25%/ })).toBeVisible();
    expect(within(shown).getByRole("row", { name: /Oz.*75%/ })).toBeVisible();
  }
  // FF-36-R002: the cent left over goes to the largest remainder (Oz here), and the words say so.
  if (method !== "fixed") expect(within(shown).getByText(
    "Remaining cent per rider, largest fraction of a cent first, then stable rider ID order · Oz")).toBeVisible();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post.mock.calls[0].slice(0, 2)).toEqual([allocations + "/preview", {
    line_id: expect.any(String), label: "Shared hauling", currency: "USD", total_cents: 10001, method,
    inputs: methods[method].inputs, prior_allocation_id: null,
  }]);
  expect(api.post.mock.calls[0][1].line_id).not.toBe("");
}

test.each([["fixed", "Approve Fixed Split"], ["percentages", "Approve Percentages Split"]])("Winter Show compares the %s preview from Event cost estimates", async (method, approve) => {
  await openCostScreen();
  await showPreview(method);
  expect(screen.getByRole("button", { name: approve })).toBeEnabled();
});

test("Winter Show previews days, retries the same approval and reopens the saved v1", async () => {
  const mounted = await openCostScreen();
  const previewRequest = api.post.getMockImplementation();
  let firstCommand;
  api.post.mockImplementation(async (url, body) => {
    if (url === allocations + "/preview") return previewRequest(url, body);
    if (url !== allocations + "/approve") throw Error("Unexpected write " + url);
    if (firstCommand) {
      expect(body).toEqual(firstCommand);
      return { data: saved };
    }
    firstCommand = body;
    saved = {
      ...split("days", body.line_id), id: "allocation-winter-v1", version: 1, event_id: event.id,
      approved_by_user_id: "trainer_tc", approved_by_name: "TC Trainer",
      approved_at: "2026-12-04T12:00:00+00:00", request_id: body.request_id,
    };
    // The server committed the command but its response was interrupted.
    throw Error("Synthetic connection interruption");
  });
  await showPreview("days");
  fireEvent.click(screen.getByRole("button", { name: "Approve Days Split" }));
  fireEvent.click(await screen.findByRole("button", { name: "Retry Approval" }));
  const approved = await screen.findByRole("region", { name: "Approved v1" });
  expect(within(approved).getByRole("row", { name: /Ada.*\$66\.67/ })).toBeVisible();
  expect(within(approved).getByRole("row", { name: /Oz.*\$33\.34/ })).toBeVisible();
  expect(within(approved).getByText(/Total.*\$100\.01/)).toBeVisible();
  expect(within(approved).getByText(/TC Trainer/)).toBeVisible();
  expect(within(approved).getByText(/2026-12-04|Dec(?:ember)? 4/i, { selector: "time" })).toHaveAttribute(
    "dateTime", saved.approved_at,
  );
  const previewBody = api.post.mock.calls[0][1];
  const approvalCalls = api.post.mock.calls.slice(1).map(call => call.slice(0, 2));
  expect(approvalCalls).toEqual(Array.from({ length: 2 }, () => [
    allocations + "/approve", { ...previewBody, preview_version: "winter-days", request_id: expect.any(String) },
  ]));
  expect(approvalCalls[0][1].request_id).not.toBe("");
  expect(approvalCalls[1][1]).toEqual(approvalCalls[0][1]);

  mounted.unmount();
  await openCostScreen();
  fireEvent.click(await screen.findByRole("button", { name: "Open Approved v1" }));
  const reopened = await screen.findByRole("region", { name: "Approved v1" });
  const oz = within(reopened).getByRole("row", { name: /Oz.*\$33\.34/ });
  expect(oz).toBeVisible();
  expect(within(oz).getByText(/withdrawal treatment unresolved/i)).toBeVisible();
  expect(within(reopened).getByRole("row", { name: /Ada.*\$66\.67/ })).toBeVisible();
  expect(within(reopened).getByText(/Total.*\$100\.01/)).toBeVisible();
  expect(within(reopened).queryByRole("button", { name: /approve/i })).toBeNull();
  expect(api.get.mock.calls.some(([url]) => url === allocations + "/" + saved.id)).toBe(true);
  expect(api.post).toHaveBeenCalledTimes(3);
});

test("Winter Show keeps the ordinary cost screen when shared allocation is disabled", async () => {
  enabled = false;
  await openCostScreen();
  expect(screen.getByRole("button", { name: "Edit estimate" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "Preview Shared Allocation" })).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("Winter Show uses the cost response's entered roster for the allocation form", async () => {
  // The event detail was loaded earlier and still includes Oz. The cost
  // response carries the current allocation roster in its own projection.
  currentParties = [allocationParties[0]];
  await openCostScreen();
  fireEvent.click(await screen.findByRole("button", { name: "Preview Shared Allocation" }));
  const form = screen.getByRole("group", { name: "New shared allocation" });
  expect(within(form).getByLabelText("Ada start date")).toBeVisible();
  expect(within(form).getByLabelText("Ada end date")).toBeVisible();
  expect(within(form).queryByLabelText("Oz start date")).toBeNull();
  expect(within(form).queryByLabelText("Tia start date")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("Winter Show revises saved v1 for Ada after Oz withdraws and keeps both versions reopenable", async () => {
  currentEvent = { ...event, version: 2, entered_total: 2,
    entries: event.entries.filter(entry => entry.rider_id !== "r_other") };
  currentParties = [allocationParties[0]];
  saved = {
    ...split("days", "winter-show-hauling"), id: "allocation-winter-v1", version: 1, event_version: 1,
    event_id: event.id, barn_id: "barn_tc", start_date: start, end_date: end,
    approved_by_user_id: "trainer_tc", approved_by_name: "TC Trainer",
    approved_at: "2026-12-04T12:00:00+00:00", request_id: "winter-approve-v1",
  };
  const draft = {
    line_id: saved.line_id, label: saved.label, currency: saved.currency, total_cents: 10001,
    method: "fixed", inputs: { r_adult: { cents: 10001 } }, prior_allocation_id: saved.id,
  };
  const preview = {
    ...draft, event_id: event.id, event_version: 2, start_date: start, end_date: end,
    rows: [{ rider_id: "r_adult", rider_name: "Ada", entries: adaEntries, cents: 10001 }],
    preview_version: "revision-two-displayed-fingerprint", rounding_rule: "exact_cents", remainder_recipients: [],
  };
  api.post.mockImplementation(async (url, body) => {
    if (url === allocations + "/preview") return { data: preview };
    if (url !== allocations + "/approve") throw Error("Unexpected write " + url);
    savedRevision = {
      ...preview, id: "allocation-winter-v2", version: 2, barn_id: saved.barn_id,
      approved_by_user_id: saved.approved_by_user_id, approved_by_name: saved.approved_by_name,
      approved_at: "2026-12-05T17:00:00+00:00", request_id: body.request_id,
    };
    return { data: savedRevision };
  });

  function assertOriginal(region) {
    expect(within(region).getByRole("row", { name: /Ada.*\$66\.67/ })).toBeVisible();
    const oz = within(region).getByRole("row", { name: /Oz.*\$33\.34/ });
    expect(oz).toBeVisible();
    expect(within(oz).getByText(/withdrawal treatment unresolved/i)).toBeVisible();
    expect(within(region).getByText(/Total.*\$100\.01/)).toBeVisible();
  }

  const mounted = await openCostScreen();
  fireEvent.click(await screen.findByRole("button", { name: "Open Approved v1" }));
  const original = await screen.findByRole("region", { name: "Approved v1" });
  assertOriginal(original);
  fireEvent.click(within(original).getByRole("button", { name: "Revise This Split" }));
  change("Split method", "fixed");
  expect(screen.queryByLabelText("Oz fixed amount")).toBeNull();
  change("Ada fixed amount", "100.01");
  fireEvent.click(screen.getByRole("button", { name: "Calculate Preview" }));
  const shown = await screen.findByRole("region", { name: "Shared allocation preview" });
  expect(within(shown).getByRole("row", { name: /Ada.*\$100\.01/ })).toBeVisible();
  expect(within(shown).queryByRole("row", { name: /Oz|Tia/ })).toBeNull();
  expect(within(shown).getByText("Planning only · Preview reference " + preview.preview_version.slice(0, 12))).toBeVisible();
  fireEvent.click(within(shown).getByRole("button", { name: "Approve Fixed Split" }));
  const revised = await screen.findByRole("region", { name: "Approved v2" });
  expect(within(revised).getByRole("row", { name: /Ada.*\$100\.01/ })).toBeVisible();
  expect(api.post.mock.calls.map(call => call.slice(0, 2))).toEqual([
    [allocations + "/preview", draft],
    [allocations + "/approve", { ...draft, preview_version: preview.preview_version, request_id: expect.any(String) }],
  ]);
  expect(savedRevision.request_id).toBeTruthy();
  expect(savedRevision.request_id).not.toBe(saved.request_id);

  mounted.unmount();
  await openCostScreen();
  fireEvent.click(await screen.findByRole("button", { name: "Open Approved v2" }));
  const reopenedRevision = await screen.findByRole("region", { name: "Approved v2" });
  expect(within(reopenedRevision).getByRole("row", { name: /Ada.*\$100\.01/ })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Open Approved v1" }));
  assertOriginal(await screen.findByRole("region", { name: "Approved v1" }));
  expect(screen.queryByRole("region", { name: "Approved v2" })).toBeNull();
  expect(api.get.mock.calls.map(([url]) => url).filter(url => url.startsWith(allocations + "/"))).toEqual([
    allocations + "/" + saved.id, allocations + "/" + savedRevision.id, allocations + "/" + saved.id,
  ]);
  expect(api.post).toHaveBeenCalledTimes(2);
});

const riderNamePairs = [
  ["NFC", "José Bell", "Jose\u0301 Bell"],
  ["whitespace", "Ana  Bell", "Ana Bell"],
  ["literal", "Sam Bell", "Sam Bell"],
];
const renderedText = text => text.normalize("NFC").replace(/\s+/g, " ").trim();
const accessibleLabel = control => renderedText(
  [computeAccessibleName(control), computeAccessibleDescription(control)].filter(Boolean).join(" "),
);

function riderNames(first, second) {
  const names = { r_adult: first, r_other: second };
  currentParties = allocationParties.map(row => ({ ...row, rider_name: names[row.rider_id] }));
  currentEvent = { ...event, entries: event.entries.map(row => ({
    ...row, rider_name: names[row.rider_id] || row.rider_name,
  })) };
  return names;
}

test.each(riderNamePairs)("Winter Show distinguishes %s rider names when assigning fixed amounts", async (_, first, second) => {
  const names = riderNames(first, second);
  api.post.mockImplementation(async (_, body) => {
    const response = split("fixed", body.line_id);
    return { data: { ...response, rows: response.rows.map(row => ({ ...row, rider_name: names[row.rider_id] })) } };
  });
  await openCostScreen();
  fireEvent.click(await screen.findByRole("button", { name: "Preview Shared Allocation" }));
  change("Line label", "Shared hauling");
  change("Amount in dollars", "100.01");
  change("Split method", "fixed");
  const form = screen.getByRole("group", { name: "New shared allocation" });
  const inputs = within(form).getAllByRole("textbox", { name: /fixed amount/i });
  expect(inputs).toHaveLength(2);
  // Locate each field by the displayed identity, independent of DOM order.
  expect(inputs.map(accessibleLabel)).toEqual(expect.arrayContaining([
    expect.stringContaining("r_adult"), expect.stringContaining("r_other"),
  ]));
  for (const [id, amount] of [["r_adult", "55.00"], ["r_other", "45.01"]]) {
    const input = inputs.find(control => accessibleLabel(control).includes(id));
    const label = input.labels[0];
    expect(label).toBeVisible();
    expect(label.textContent).toContain(names[id]);
    expect(label.textContent).toContain(id);
    expect(accessibleLabel(input)).toContain(renderedText(names[id]));
    fireEvent.change(input, { target: { value: amount } });
  }
  fireEvent.click(screen.getByRole("button", { name: "Calculate Preview" }));
  const [url, request] = api.post.mock.calls[0] || [];
  expect(url).toBe(allocations + "/preview");
  expect(request?.inputs).toEqual({ r_adult: { cents: 5500 }, r_other: { cents: 4501 } });
  const shown = await screen.findByRole("region", { name: "Shared allocation preview" });
  expect(within(shown).getByRole("row", { name: /r_adult.*\$55\.00/ })).toBeVisible();
  expect(within(shown).getByRole("row", { name: /r_other.*\$45\.01/ })).toBeVisible();
});

test("Winter Show identifies the rider receiving the remainder when names render alike", async () => {
  const names = riderNames("Ana  Bell", "Ana Bell");
  api.post.mockImplementation(async (_, body) => {
    const response = split("days", body.line_id);
    // Equal remainders: the tie goes to the stable rider ID.
    return { data: { ...response, remainder_recipients: ["r_adult"], inputs: {
      r_adult: { start_date: start, end_date: start }, r_other: { start_date: start, end_date: start },
    }, rows: response.rows.map(row => ({
      ...row, rider_name: names[row.rider_id], cents: row.rider_id === "r_adult" ? 5001 : 5000,
    })) } };
  });
  await openCostScreen();
  fireEvent.click(await screen.findByRole("button", { name: "Preview Shared Allocation" }));
  change("Line label", "Shared hauling");
  change("Amount in dollars", "100.01");
  const form = screen.getByRole("group", { name: "New shared allocation" });
  // Both get the same dates, so field order cannot decide the remainder.
  for (const field of ["start date", "end date"]) {
    const inputs = within(form).getAllByLabelText(new RegExp(field));
    expect(inputs).toHaveLength(2);
    inputs.forEach(input => fireEvent.change(input, { target: { value: start } }));
  }
  fireEvent.click(screen.getByRole("button", { name: "Calculate Preview" }));
  const shown = await screen.findByRole("region", { name: "Shared allocation preview" });
  expect(within(shown).getByRole("row", { name: /r_adult.*\$50\.01/ })).toBeVisible();
  expect(within(shown).getByRole("row", { name: /r_other.*\$50\.00/ })).toBeVisible();
  const remainder = within(shown).getByText(/remaining cent per rider/i);
  expect(remainder).toBeVisible();
  expect(remainder).toHaveTextContent(/Ana Bell.*r_adult/);
  expect(remainder).not.toHaveTextContent("r_other");
});

// FF-36-R002: a split recorded before largest remainder says "floor_then_rider_id", and its words stay its own.
test("a split recorded under the earlier cent rule keeps its own words", async () => {
  api.post.mockImplementation(async (_, body) => {
    const response = split("days", body.line_id);
    return { data: { ...response, rounding_rule: "floor_then_rider_id", remainder_recipients: ["r_adult"],
      rows: response.rows.map(row => ({ ...row, cents: row.rider_id === "r_adult" ? 6668 : 3333 })) } };
  });
  await openCostScreen();
  fireEvent.click(await screen.findByRole("button", { name: "Preview Shared Allocation" }));
  change("Line label", "Shared hauling");
  change("Amount in dollars", "100.01");
  change("Ada start date", start);
  change("Ada end date", end);
  change("Oz start date", end);
  change("Oz end date", end);
  fireEvent.click(screen.getByRole("button", { name: "Calculate Preview" }));
  const shown = await screen.findByRole("region", { name: "Shared allocation preview" });
  expect(within(shown).getByText("Remaining cent per rider in stable rider ID order · Ada")).toBeVisible();
  expect(within(shown).queryByText(/largest fraction of a cent/)).toBeNull();
});

const receiptLabelPairs = [
  ["NFC", "José hauling", "Jose\u0301 hauling"],
  ["whitespace", "Shared  hauling", "Shared hauling"],
  ["literal", "Shared hauling", "Shared hauling"],
];

function sameVersionReceipts(first, second) {
  const approval = {
    version: 1, event_id: event.id, event_version: 1, barn_id: "barn_tc", start_date: start, end_date: end,
    approved_by_user_id: "trainer_tc", approved_by_name: "TC Trainer", approved_at: "2026-12-04T12:00:00+00:00",
  };
  saved = { ...split("days", "hauling-first"), ...approval, label: first, id: "allocation-first", request_id: "approve-first" };
  savedRevision = {
    ...split("fixed", "hauling-second"), ...approval, label: second, id: "allocation-second", request_id: "approve-second",
  };
  return [saved, savedRevision];
}

function receiptReadSince(index) {
  return api.get.mock.calls.slice(index).map(([url]) => url).filter(url => url.startsWith(allocations + "/"));
}

async function assertReceiptContents(receipt) {
  const approved = await screen.findByRole("region", { name: "Approved v1" });
  expect(within(approved).getByText(receipt.label, {
    normalizer: text => text,
  })).toBeVisible();
  const amount = receipt.method === "days" ? /Ada.*\$66\.67/ : /Ada.*\$55\.00/;
  expect(within(approved).getByRole("row", { name: amount })).toBeVisible();
}

test("Winter Show ignores a pending allocation 401 when the event version replaces the panel", async () => {
  const [oldReceipt, currentReceipt] = sameVersionReceipts("Old hauling", "Current hauling");
  const get = api.get.getMockImplementation();
  let rejectOldRead;
  api.get.mockImplementation((url, config) => url === allocations + "/" + oldReceipt.id
    ? new Promise((_, reject) => { rejectOldRead = reject; })
    : get(url, config));
  // Keep the workspace live so only the replaced panel can invalidate its read.
  const scope = { user: mockUser, capture: () => () => true, lock: jest.fn(),
    requestConfig: { _expectedUser: mockUser.id, _expectedBarn: mockUser.barn_id } };
  const panel = (version, { id, label }) => <MemoryRouter>
    <EventEstimates event={{ ...event, version }} scope={scope} data={{
      label: "Event estimate", items: [], parties: {}, can_preview_shared_allocation: true,
      shared_allocation_parties: allocationParties, shared_allocations: [{ id, label, version: 1 }],
    }} />
  </MemoryRouter>;
  const mounted = render(panel(1, oldReceipt));
  fireEvent.click(screen.getByRole("button", { name: "Open Approved v1" }));
  expect(api.get).toHaveBeenCalledWith(allocations + "/" + oldReceipt.id, scope.requestConfig);

  mounted.rerender(panel(2, currentReceipt));
  fireEvent.click(screen.getByRole("button", { name: "Open Approved v1" }));
  await assertReceiptContents(currentReceipt);
  await act(async () => { rejectOldRead({ response: { status: 401 } }); });
  expect(scope.lock).not.toHaveBeenCalled();
  await assertReceiptContents(currentReceipt);
});

test.each(receiptLabelPairs)("Winter Show opens each saved v1 when line labels collide by %s", async (_, first, second) => {
  const receipts = sameVersionReceipts(first, second);
  await openCostScreen();
  const controls = await screen.findAllByRole("button", { name: /Open Approved v1/ });
  expect(controls).toHaveLength(2);
  expect(controls.map(accessibleLabel)).toEqual(expect.arrayContaining(
    receipts.map(receipt => expect.stringContaining(receipt.id)),
  ));
  for (const receipt of receipts) {
    const control = controls.find(button => accessibleLabel(button).includes(receipt.id));
    expect(control).toBeVisible();
    expect(control).toHaveTextContent(receipt.id);
    const label = within(control.closest('[role="group"]')).getByText(receipt.label, { normalizer: text => text });
    expect(label).toBeVisible();
    const from = api.get.mock.calls.length;
    fireEvent.click(control);
    expect(receiptReadSince(from)).toEqual([allocations + "/" + receipt.id]);
    await assertReceiptContents(receipt);
  }
  expect(api.post).not.toHaveBeenCalled();
});

test.each(receiptLabelPairs)("Winter Show follows each cancellation impact link when v1 labels collide by %s", async (_, first, second) => {
  const receipts = sameVersionReceipts(first, second);
  const get = api.get.getMockImplementation();
  api.get.mockImplementation(async (url, config) => {
    if (url !== eventPath + "/withdrawal-preview") return get(url, config);
    return { data: {
      scope: "event", preview_version: "winter-cancel-impact", families: 2, show_office_to_contact: 0,
      affected: event.entries.filter(row => row.state === "entered").map(row => ({
        entry_id: row.id, rider_name: row.rider_name, state: row.state,
      })),
      downstream: { shared_costs: "approved_allocations" },
      shared_allocations: receipts.map(({ id, label, version }) => ({ allocation_id: id, label, version })),
    } };
  });

  for (const receipt of receipts) {
    const mounted = renderEventRoutes();
    fireEvent.click(await screen.findByRole("link", { name: "Winter Show" }));
    fireEvent.click(await screen.findByRole("button", { name: "Cancel Event" }));
    const panel = await screen.findByRole("region", { name: "Cancel Event" });
    const links = within(panel).getAllByRole("link", { name: /Approved v1/ });
    expect(links).toHaveLength(2);
    expect(links.map(accessibleLabel)).toEqual(expect.arrayContaining(
      receipts.map(item => expect.stringContaining(item.id)),
    ));
    const link = links.find(action => accessibleLabel(action).includes(receipt.id));
    expect(link).toBeVisible();
    expect(link.textContent).toContain(receipt.label);
    expect(link).toHaveTextContent(receipt.id);
    const selected = link.getAttribute("href");
    expect(selected).toBe(eventPath + "/costs?allocation=" + receipt.id);
    mounted.unmount();
    // Follow the chosen anchor through the app route without a browser document reload.
    const from = api.get.mock.calls.length;
    const opened = renderEventRoutes(selected);
    await assertReceiptContents(receipt);
    expect(receiptReadSince(from)).toEqual([allocations + "/" + receipt.id]);
    opened.unmount();
  }
  expect(api.post).not.toHaveBeenCalled();
});
