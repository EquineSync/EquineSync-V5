import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { activeBarn, api, sessionIdentity } from "../lib/api";
import OwnerTemporaryRequestHistory from "./OwnerTemporaryRequestHistory";

let mockUser;
let history;
let options;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({
  ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() },
}));

const horses = [{ id: "fern", name: "Fern", owned: true }, { id: "rowan", name: "Rowan", owned: true },
  { id: "ward", name: "Ward", guarded: true }];
const path = "/horses/fern/temporary-requests";
const requested = "Synthetic hoof check";
const dates = { start_date: "2026-12-20", end_date: "2026-12-23" };
const receipt = { id: "tmpr-exact", horse_id: "fern", barn_id: "b1", requested_by: "o1",
  kind: "service", status: "pending", requested, requested_dates: dates };
const response = items => ({ data: { items } });
const route = () => <OwnerTemporaryRequestHistory horses={horses} />;
const form = () => screen.findByRole("form", { name: "Request a temporary service" });
const change = (region, label, value) => fireEvent.change(within(region).getByLabelText(label), { target: { value } });
function fill(region, mode = "staff_review") {
  change(region, "Requested service", requested);
  change(region, "Start date", dates.start_date);
  change(region, "End date", dates.end_date);
  change(region, "Afterward", mode);
  if (mode === "arrangement") change(region, "Arrangement afterward", "Resume the usual schedule.");
}
const submit = region => fireEvent.submit(region);
function selectHorse(id = "fern") {
  fireEvent.change(screen.getByLabelText("Horse"), { target: { value: id } });
}
function mount() {
  const view = render(route());
  selectHorse();
  return view;
}
beforeEach(() => {
  jest.resetAllMocks();
  mockUser = { id: "o1", role: "horse_owner", barn_id: "b1", minor_status: "adult" };
  activeBarn.set("b1");
  sessionIdentity.set(mockUser);
  history = jest.fn().mockResolvedValue(response([]));
  options = jest.fn(horse => Promise.resolve({ data: { horse_id: horse, may_ask: true, why_not: null,
    providers: [], documents: [], max_documents: 10 } }));
  api.get.mockImplementation((url, config) => (url.endsWith("/options") ? options(url.split("/")[2], config) : history(url, config)));
  api.post.mockResolvedValue({ status: 201, data: receipt });
});
afterEach(() => { sessionIdentity.set(null); activeBarn.clear(); });

test.each(["arrangement", "staff_review"])("one explicit %s submission confirms the exact pending ID in horse history", async mode => {
  let acknowledge;
  api.post.mockImplementation(() => new Promise(resolve => { acknowledge = resolve; }));
  history.mockResolvedValueOnce(response([])).mockResolvedValueOnce(response([receipt]));
  mount();
  const region = await form();
  fill(region, mode);
  if (mode === "arrangement") change(region, "Instructions (optional)", "Use the east aisle.");
  submit(region);
  submit(region);
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(path, {
    kind: "service", requested, ...dates,
    ...(mode === "arrangement" ? { instructions: "Use the east aisle." } : {}),
    afterward: mode === "arrangement" ? { mode, arrangement: "Resume the usual schedule." } : { mode },
  }, expect.objectContaining({ _expectedUser: "o1", _expectedBarn: "b1", _expectedSessionVersion: sessionIdentity.version(), _renewOnly: true }));
  await act(async () => acknowledge({ status: 201, data: receipt }));
  expect(await screen.findByText("Request confirmed in history.")).toBeInTheDocument();
  expect(screen.getByText("Pending")).toBeInTheDocument();
  expect(history.mock.calls.map(([url]) => url)).toEqual([path, path]);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("required service, dates in order and a described arrangement are enforced at submission", async () => {
  mount();
  const region = await form();
  submit(region);
  fill(region, "arrangement");
  change(region, "End date", "2026-12-01");
  submit(region);
  change(region, "End date", dates.end_date);
  change(region, "Arrangement afterward", "   ");
  submit(region);
  expect(api.post).not.toHaveBeenCalled();
});

test("a similar pending row cannot confirm a returned ID; refresh can later find it", async () => {
  history.mockResolvedValueOnce(response([])).mockResolvedValueOnce(response([{ ...receipt, id: "different" }]))
    .mockResolvedValueOnce(response([receipt]));
  mount();
  const region = await form();
  fill(region);
  submit(region);
  fireEvent.click(await screen.findByRole("button", { name: "Refresh request history" }));
  expect(await screen.findByText("Request confirmed in history.")).toBeInTheDocument();
  expect(history).toHaveBeenCalledTimes(3);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test.each([true, false])("lost acknowledgement permits only a GET even with a matching row: %s", async matches => {
  api.post.mockRejectedValue(new Error("Connection lost"));
  history.mockResolvedValueOnce(response([])).mockResolvedValueOnce(response(matches ? [receipt] : []));
  mount();
  const region = await form();
  fill(region);
  submit(region);
  fireEvent.click(await screen.findByRole("button", { name: "Refresh request history" }));
  await screen.findByText(/could not confirm whether/i);
  expect(screen.queryByText("Request confirmed in history.")).toBeNull();
  expect(screen.queryByRole("button", { name: "Submit request" })).toBeNull();
  expect(history.mock.calls.map(([url]) => url)).toEqual([path, path]);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test.each([403, 404])("a %s on submission withholds the form and server detail", async status => {
  api.post.mockRejectedValue({ response: { status, data: { detail: "Synthetic private reason" } } });
  mount();
  const region = await form();
  fill(region);
  submit(region);
  expect(await screen.findByText(/cannot submit|submission is unavailable/i)).toBeInTheDocument();
  expect(screen.queryByDisplayValue(requested)).toBeNull();
  expect(screen.queryByText(/Synthetic private reason/)).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("switch off on the first read withholds submission, and minor owners see history only", async () => {
  history.mockRejectedValueOnce({ response: { status: 404 } });
  const view = mount();
  await screen.findByText(/aren't available/i);
  expect(screen.queryByRole("form")).toBeNull();
  view.unmount();
  mockUser = { ...mockUser, minor_status: "minor_13_to_17" };
  sessionIdentity.set(mockUser);
  options.mockImplementation(async horse => ({ data: { horse_id: horse, may_ask: false, why_not: "minor", providers: [], documents: [], max_documents: 10 } }));
  mount();
  await screen.findByText("No temporary requests for this horse.");
  await screen.findByText(/can't be made from an account for someone under 18/);
  expect(screen.queryByRole("form")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test.each(["issuer", "barn"])("a stale %s at submit time sends nothing", async dimension => {
  mount();
  const region = await form();
  fill(region);
  if (dimension === "issuer") sessionIdentity.set({ ...mockUser, id: "o2" });
  else activeBarn.set("b2");
  submit(region);
  expect(api.post).not.toHaveBeenCalled();
});

test("a late acknowledgement after selecting another horse cannot refresh or confirm the old request", async () => {
  let finish;
  api.post.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  mount();
  const region = await form();
  fill(region);
  submit(region);
  selectHorse("rowan");
  await screen.findByText("No temporary requests for this horse.");
  await act(async () => finish({ status: 201, data: receipt }));
  expect(screen.queryByText("Request confirmed in history.")).toBeNull();
  expect(screen.queryByDisplayValue(requested)).toBeNull();
  expect(history.mock.calls.map(([url]) => url)).toEqual([path, "/horses/rowan/temporary-requests"]);
});

describe("owner care-change requests", () => {
  const changeText = "Use the synthetic turnout schedule.";
  const pending = { ...receipt, kind: "care_change", requested: changeText };
  const reviewMessage = "Care-change request recorded. It awaits review. Submitting this request did not change care instructions, tasks or medication.";

  async function careForm(mode = "staff_review") {
    const region = await form();
    change(region, "Request type", "care_change");
    change(region, "Requested care change", changeText);
    change(region, "Start date", dates.start_date);
    change(region, "End date", dates.end_date);
    change(region, "Afterward", mode);
    return region;
  }

  test.each(["staff_review", "arrangement"])("one pending care change with %s is confirmed by exact ID", async mode => {
    let acknowledge;
    api.post.mockImplementation(() => new Promise(resolve => { acknowledge = resolve; }));
    history.mockResolvedValueOnce(response([])).mockResolvedValueOnce(response([{ ...pending, id: "other" }]))
      .mockResolvedValueOnce(response([pending]));
    mount();
    const region = await careForm(mode);
    if (mode === "arrangement") {
      change(region, "Arrangement afterward", "Review at the next visit.");
      change(region, "Instructions (optional)", " Ask the owner first. ");
    }
    submit(region);
    submit(region);
    expect(api.post.mock.calls).toEqual([[path, {
      kind: "care_change", requested: changeText, ...dates,
      ...(mode === "arrangement" ? { instructions: "Ask the owner first." } : {}),
      afterward: mode === "arrangement" ? { mode, arrangement: "Review at the next visit." } : { mode },
    }, expect.objectContaining({ _expectedUser: "o1", _expectedBarn: "b1", _renewOnly: true })]]);
    await act(async () => acknowledge({ status: 201, data: pending }));
    expect(screen.queryByText(reviewMessage)).toBeNull();
    fireEvent.click(await screen.findByRole("button", { name: "Refresh request history" }));
    expect(await screen.findByText(reviewMessage)).toBeInTheDocument();
    expect(history.mock.calls.map(([url]) => url)).toEqual([path, path, path]);
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("a request decided before readback is confirmed without claiming it still awaits review", async () => {
    api.post.mockResolvedValue({ status: 201, data: pending });
    history.mockResolvedValueOnce(response([])).mockResolvedValueOnce(response([{ ...pending, status: "declined" }]));
    mount();
    submit(await careForm());
    await screen.findByText("Request confirmed in history.");
    expect(screen.getByText("Declined")).toBeInTheDocument();
    expect(screen.queryByText(reviewMessage)).toBeNull();
  });

  test("care change requires a description, ordered dates and the chosen afterward arrangement", async () => {
    mount();
    const region = await careForm("arrangement");
    change(region, "Arrangement afterward", "Return to review.");
    change(region, "Requested care change", "   ");
    submit(region);
    change(region, "Requested care change", changeText);
    change(region, "End date", "2026-12-19");
    submit(region);
    change(region, "End date", dates.end_date);
    change(region, "Arrangement afterward", "   ");
    submit(region);
    expect(api.post).not.toHaveBeenCalled();
  });

  test("lost acknowledgement permits only a history read even with matching care text", async () => {
    api.post.mockRejectedValue(new Error("Connection lost"));
    history.mockResolvedValueOnce(response([])).mockResolvedValueOnce(response([pending]));
    mount();
    submit(await careForm());
    fireEvent.click(await screen.findByRole("button", { name: "Refresh request history" }));
    await screen.findByText(/could not confirm whether/i);
    expect(screen.queryByText(reviewMessage)).toBeNull();
    expect(screen.queryByRole("button", { name: "Submit request" })).toBeNull();
    expect(history.mock.calls.map(([url]) => url)).toEqual([path, path]);
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test.each(["issuer", "barn"])("a stale %s cannot submit a care change", async dimension => {
    mount();
    const region = await careForm();
    if (dimension === "issuer") sessionIdentity.set({ ...mockUser, id: "o2" });
    else activeBarn.set("b2");
    submit(region);
    expect(api.post).not.toHaveBeenCalled();
  });

  test("a late care acknowledgement cannot confirm or refresh after a horse switch", async () => {
    let finish;
    api.post.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
    mount();
    submit(await careForm());
    selectHorse("rowan");
    await screen.findByText("No temporary requests for this horse.");
    await act(async () => finish({ status: 201, data: pending }));
    expect(screen.queryByText(reviewMessage)).toBeNull();
    expect(history.mock.calls.map(([url]) => url)).toEqual([path, "/horses/rowan/temporary-requests"]);
  });

  test("a refused care request clears the draft and keeps server details private", async () => {
    api.post.mockRejectedValue({ response: { status: 403, data: { detail: "Synthetic private detail" } } });
    mount();
    submit(await careForm());
    await screen.findByText("Request submission is unavailable.");
    expect(screen.queryByDisplayValue(changeText)).toBeNull();
    expect(screen.queryByText("Synthetic private detail")).toBeNull();
    expect(api.post).toHaveBeenCalledTimes(1);
  });
});
