import React from "react";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { TrainingEventDetail, TrainingEventsList } from "./TrainingEvents";
import TrainingEventTravel from "./TrainingEventTravel";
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
  }, cents: [6668, 3333], amounts: ["$66.68", "$33.33"], remainder: ["r_adult"] },
  fixed: { label: "Fixed amounts", inputs: { r_adult: { cents: 5500 }, r_other: { cents: 4501 } },
    cents: [5500, 4501], amounts: ["$55.00", "$45.01"], remainder: [] },
  percentages: { label: "Percentages", inputs: { r_adult: { basis_points: 2500 }, r_other: { basis_points: 7500 } },
    cents: [2501, 7500], amounts: ["$25.01", "$75.00"], remainder: ["r_adult"] },
};

const split = (method, lineId) => ({
  line_id: lineId, label: "Shared hauling", currency: "USD", total_cents: 10001, prior_allocation_id: null,
  method, inputs: methods[method].inputs, preview_version: "winter-" + method,
  rounding_rule: method === "fixed" ? "exact_cents" : "floor_then_rider_id",
  remainder_recipients: methods[method].remainder,
  // The API can return rows in a different order from the cent rule.
  rows: [
    { rider_id: "r_other", rider_name: "Oz", entries: ozEntries, cents: methods[method].cents[1] },
    { rider_id: "r_adult", rider_name: "Ada", entries: adaEntries, cents: methods[method].cents[0] },
  ],
});

let saved;
let enabled;
beforeEach(() => {
  jest.resetAllMocks();
  resetTrainingEventsAvailable();
  mockUser = { id: "trainer_tc", barn_id: "barn_tc", role: "trainer", minor_status: "adult" };
  saved = null;
  enabled = true;
  api.get.mockImplementation(async url => {
    if (url === home + "/capabilities") return { data: { available: true } };
    if (url === home) return { data: { items: [event] } };
    if (url === "/training-event-templates") return { data: { items: [] } };
    if (url === eventPath) return { data: event };
    if (url === eventPath + "/documents") return { data: { requirements: [], entries: [], can_review: true } };
    if (url === eventPath + "/estimate") return { data: {
      event_id: event.id, version: 1, estimate_version: "ordinary-estimate",
      label: "Estimate only: not an invoice, a charge or a promised price.",
      items: [{ id: "estimate-line", kind: "hauling", label: "Hauling estimate", basis: "shared", amount_cents: 10001 }],
      parties: {}, can_preview_shared_allocation: enabled,
      ...(enabled && { shared_allocations: saved ? [{ id: saved.id, version: saved.version, label: saved.label }] : [] }),
    } };
    if (saved && url === allocations + "/" + saved.id) return { data: {
      receipt: saved, withdrawals: [{
        rider_id: "r_other", approved_cents: 3333, status: "unresolved",
        entry_id: "en1", entry_version: 2, accepted_term: null,
      }],
    } };
    throw Error("Unexpected read " + url);
  });
  api.post.mockImplementation(async (url, body) => {
    if (url !== allocations + "/preview") throw Error("Unexpected write " + url);
    return { data: split(body.method, body.line_id) };
  });
});

async function openCostScreen() {
  const mounted = render(<MemoryRouter initialEntries={[home]}><Routes>
    <Route path={home} element={<TrainingEventsList />} />
    <Route path={home + "/:eventId"} element={<TrainingEventDetail />} />
    <Route path={home + "/:eventId/costs"} element={<TrainingEventTravel section="costs" />} />
  </Routes></MemoryRouter>);
  fireEvent.click(await screen.findByRole("link", { name: "Winter Show" }));
  fireEvent.click(await screen.findByRole("link", { name: "Event cost estimates" }));
  await screen.findByRole("heading", { name: "Event cost estimates" });
  await screen.findByText(/Hauling estimate/);
  return mounted;
}

const change = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

async function showPreview(method) {
  fireEvent.click(await screen.findByRole("button", { name: "Preview shared allocation" }));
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
  fireEvent.click(screen.getByRole("button", { name: "Calculate preview" }));
  const shown = await screen.findByRole("region", { name: "Shared allocation preview" });
  expect(within(shown).getByText("Shared hauling")).toBeVisible();
  expect(within(shown).getByText(methods[method].label)).toBeVisible();
  expect(within(shown).getByText(/Total.*\$100\.01/)).toBeVisible();
  expect(within(shown).getByRole("row", { name: new RegExp("Ada.*" + methods[method].amounts[0].replace("$", "\\$")) })).toBeVisible();
  expect(within(shown).getByRole("row", { name: new RegExp("Oz.*" + methods[method].amounts[1].replace("$", "\\$")) })).toBeVisible();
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
  if (method !== "fixed") expect(within(shown).getByText(/remaining cent.*Ada|Ada.*remaining cent/i)).toBeVisible();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post.mock.calls[0].slice(0, 2)).toEqual([allocations + "/preview", {
    line_id: expect.any(String), label: "Shared hauling", currency: "USD", total_cents: 10001, method,
    inputs: methods[method].inputs, prior_allocation_id: null,
  }]);
  expect(api.post.mock.calls[0][1].line_id).not.toBe("");
}

test.each(["fixed", "percentages"])("Winter Show compares the %s preview from Event cost estimates", async method => {
  await openCostScreen();
  await showPreview(method);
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
  fireEvent.click(screen.getByRole("button", { name: "Approve days split" }));
  fireEvent.click(await screen.findByRole("button", { name: "Retry approval" }));
  const approved = await screen.findByRole("region", { name: "Approved v1" });
  expect(within(approved).getByRole("row", { name: /Ada.*\$66\.68/ })).toBeVisible();
  expect(within(approved).getByRole("row", { name: /Oz.*\$33\.33/ })).toBeVisible();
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
  fireEvent.click(await screen.findByRole("button", { name: "Open approved v1" }));
  const reopened = await screen.findByRole("region", { name: "Approved v1" });
  const oz = within(reopened).getByRole("row", { name: /Oz.*\$33\.33/ });
  expect(oz).toBeVisible();
  expect(within(oz).getByText(/withdrawal treatment unresolved/i)).toBeVisible();
  expect(within(reopened).getByRole("row", { name: /Ada.*\$66\.68/ })).toBeVisible();
  expect(within(reopened).getByText(/Total.*\$100\.01/)).toBeVisible();
  expect(within(reopened).queryByRole("button", { name: /approve/i })).toBeNull();
  expect(api.get.mock.calls.some(([url]) => url === allocations + "/" + saved.id)).toBe(true);
  expect(api.post).toHaveBeenCalledTimes(3);
});

test("Winter Show keeps the ordinary cost screen when shared allocation is disabled", async () => {
  enabled = false;
  await openCostScreen();
  expect(screen.getByRole("button", { name: "Edit estimate" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "Preview shared allocation" })).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});
