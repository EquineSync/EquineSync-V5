import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import OwnerHorses from "./OwnerHorses";
import { activeBarn, api } from "../lib/api";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({
  ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn(), delete: jest.fn() },
}));
jest.mock("../components/TackSetupsCard", () => ({ TackSetupsCard: () => null }));
jest.mock("../components/EquipmentComparisonCard", () => () => null);
jest.mock("../components/TackLoansCard", () => () => null);
jest.mock("../components/OwnerTackCard", () => () => null);
jest.mock("../components/TackRecommendationsCard", () => ({ MyTackRecommendations: () => null }));
jest.mock("../components/RecurringSuppliesCard", () => ({ RecurringOrdersCard: () => null }));

const copy = "Staff sent this change for care approval. If it is approved, the barn records it in the horse's care plan. Nothing here changed the horse's instructions.";
const horses = ["fern", "rowan"].map(id => ({ id, name: id, owned: true }));
const care = { id: "care1", horse_id: "fern", kind: "care_change", status: "care_approval_needed",
  note: "Synthetic private note", instructions: "Synthetic instructions",
  requested: "Synthetic request", decision: { by: "Synthetic private decider", reason: "Synthetic reason" } };
const response = items => ({ data: { items } });
const path = id => "/horses/" + id + "/temporary-requests";
const page = () => <MemoryRouter><OwnerHorses /></MemoryRouter>;
const history = () => screen.findByRole("region", { name: "Temporary request history" });
const select = (region, id) => fireEvent.change(within(region).getByLabelText("Horse"), { target: { value: id } });
let read;
beforeEach(() => {
  jest.resetAllMocks();
  activeBarn.set("b1");
  mockUser = { id: "owner1", role: "horse_owner", barn_id: "b1", minor_status: "adult" };
  read = jest.fn().mockResolvedValue(response([care]));
  api.get.mockImplementation((url, config) => {
    if (url === "/owner/horses") return Promise.resolve(response(horses));
    if (url.endsWith("/options")) return Promise.resolve({ data: { horse_id: url.split("/")[2], may_ask: false, why_not: "minor",
      providers: [], documents: [], max_documents: 10 } });
    return url === "/temporary-requests/capabilities" ? Promise.resolve({ data: { available: true } }) : read(url, config);
  });
});
afterEach(() => {
  for (const verb of ["post", "put", "patch", "delete"]) expect(api[verb]).not.toHaveBeenCalled();
  activeBarn.clear();
});

test("the selected horse receives fixed care-plan guidance only on its matching row in the original read", async () => {
  const pending = { ...care, id: "care2", status: "pending", note: copy };
  const service = { ...care, id: "svc", kind: "service", status: "approved", note: copy };
  read.mockResolvedValue(response([service, care, pending]));
  render(page()); const region = await history();
  expect(read).not.toHaveBeenCalled();
  select(region, "fern");
  const note = await within(region).findByText(copy);
  expect(note.closest("li")).toHaveTextContent("Care approval needed");
  expect(within(region).getAllByText(copy)).toHaveLength(1);
  expect(within(region).getByText("Approved").closest("li")).not.toHaveTextContent(copy);
  expect(within(region).getByText("Pending").closest("li")).not.toHaveTextContent(copy);
  expect(region).not.toHaveTextContent("Synthetic private");
  expect(read.mock.calls).toEqual([[path("fern"), expect.objectContaining({ _expectedUser: "owner1", _expectedBarn: "b1" })]]);
});

test("a malformed service row carrying the care status or copied note cannot announce a care change", async () => {
  read.mockResolvedValue(response([{ ...care, kind: "service", note: copy }]));
  render(page()); const region = await history(); select(region, "fern");
  await within(region).findByText("Care approval needed");
  expect(region).not.toHaveTextContent(copy);
  expect(read).toHaveBeenCalledTimes(1);
});

test("a matching care status returned under the wrong horse is withheld", async () => {
  render(page()); const region = await history(); select(region, "rowan");
  await within(region).findByRole("alert");
  expect(region).not.toHaveTextContent(copy);
  expect(read.mock.calls.map(([url]) => url)).toEqual([path("rowan")]);
});

test.each([403, 404])("a %s read on a new selection clears previous guidance and hides server text", async status => {
  render(page()); const region = await history(); select(region, "fern");
  await within(region).findByText(copy);
  read.mockRejectedValueOnce({ response: { status, data: { detail: "Synthetic private refusal" } } });
  select(region, "rowan");
  await within(region).findByText(/aren't available/i);
  expect(region).not.toHaveTextContent(copy);
  expect(region).not.toHaveTextContent("Synthetic private");
  expect(read.mock.calls.map(([url]) => url)).toEqual([path("fern"), path("rowan")]);
});

test.each(["horse", "account", "barn"])("a late care row cannot restore the explanation after a %s switch", async dimension => {
  let finish;
  read.mockResolvedValueOnce(response([care])).mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  const view = render(page()); let region = await history();
  select(region, "fern");
  await within(region).findByText(copy);
  select(region, "rowan");
  expect(region).not.toHaveTextContent(copy);
  if (dimension === "account") mockUser = { ...mockUser, id: "owner2" };
  if (dimension === "barn") activeBarn.set("b2");
  if (dimension !== "horse") { view.rerender(page()); region = await history(); }
  read.mockResolvedValueOnce(response([{ ...care, id: "current", kind: "service", status: "pending" }]));
  select(region, "fern");
  await within(region).findByText("Pending");
  await act(async () => finish(response([{ ...care, horse_id: "rowan" }])));
  expect(region).toHaveTextContent("Pending");
  expect(region).not.toHaveTextContent(copy);
  expect(region).not.toHaveTextContent("Synthetic private");
  expect(read.mock.calls.map(([url]) => url)).toEqual([path("fern"), path("rowan"), path("fern")]);
});

describe("approved service end dates", () => {
  const endedCopy = "This request has ended. Nothing was restored or marked done automatically; check the horse's current instructions and the approved arrangement afterward.";
  const service = { id: "service1", horse_id: "fern", kind: "service", status: "approved", phase: "ended",
    decision: { approved_dates: { start_date: "2026-12-10", end_date: "2026-12-13" }, approved_arrangement: "Synthetic arrangement" },
    note: "Synthetic private response note" };

  test("the matching ended service gets the fixed explanation in the original history GET", async () => {
    read.mockResolvedValue(response([care, service]));
    render(page()); const region = await history(); select(region, "fern");
    const message = await within(region).findByText(endedCopy);
    expect(message.closest("li")).toHaveTextContent("Approved");
    expect(message.closest("li")).toHaveTextContent("2026-12-13");
    expect(within(region).getByText(copy).closest("li")).not.toHaveTextContent(endedCopy);
    expect(region).not.toHaveTextContent("Synthetic private");
    expect(read.mock.calls.map(([url]) => url)).toEqual([path("fern")]);
  });

  test("on the barn-local end day an in-effect service omits the explanation even when UTC is a day ahead", async () => {
    jest.useFakeTimers();
    try {
      // 17:00 December 14 in Los Angeles; the approved end date includes that entire barn-local day.
      jest.setSystemTime(new Date("2026-12-15T01:00:00Z"));
      read.mockResolvedValue(response([{ ...service, phase: "in_effect", note: endedCopy,
        decision: { approved_dates: { start_date: "2026-12-10", end_date: "2026-12-14" } } }]));
      render(page()); const region = await history(); select(region, "fern");
      await within(region).findByText("2026-12-14");
      expect(region).not.toHaveTextContent(endedCopy);
      expect(read).toHaveBeenCalledTimes(1);
    } finally { jest.useRealTimers(); }
  });

  test.each([
    ["upcoming", { phase: "upcoming", decision: { approved_dates: { start_date: "2030-01-01", end_date: "2030-01-05" } } }],
    ["missing phase", { phase: undefined }],
    ["nonapproved", { status: "declined" }],
    ["nonservice", { kind: "care_change" }],
  ])("%s cannot display a copied end note", async (_, fields) => {
    read.mockResolvedValue(response([{ ...service, ...fields, note: endedCopy }]));
    render(page()); const region = await history(); select(region, "fern");
    await within(region).findByText("Approved dates");
    expect(region).not.toHaveTextContent(endedCopy);
    expect(read).toHaveBeenCalledTimes(1);
  });

  test.each([403, 404])("a %s clears previous end guidance without exposing refusal detail", async status => {
    read.mockResolvedValueOnce(response([service])).mockRejectedValueOnce({ response: { status, data: { detail: "Synthetic private refusal" } } });
    render(page()); const region = await history(); select(region, "fern");
    await within(region).findByText(endedCopy);
    select(region, "rowan");
    await within(region).findByText(/aren't available/i);
    expect(region).not.toHaveTextContent(endedCopy);
    expect(region).not.toHaveTextContent("Synthetic private");
    expect(read.mock.calls.map(([url]) => url)).toEqual([path("fern"), path("rowan")]);
  });

  test.each(["horse", "account", "barn"])("a late ended row cannot populate a new %s context", async dimension => {
    let finish;
    read.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    const view = render(page()); let region = await history(); select(region, "fern");
    expect(read).toHaveBeenCalledTimes(1);
    if (dimension === "account") mockUser = { ...mockUser, id: "owner2" };
    if (dimension === "barn") activeBarn.set("b2");
    if (dimension !== "horse") { view.rerender(page()); region = await history(); }
    read.mockResolvedValueOnce(response([{ ...care, horse_id: "rowan" }]));
    select(region, "rowan");
    await within(region).findByText(copy);
    await act(async () => finish(response([service])));
    expect(region).not.toHaveTextContent(endedCopy);
    expect(region).toHaveTextContent(copy);
    expect(read.mock.calls.map(([url]) => url)).toEqual([path("fern"), path("rowan")]);
  });
});
