import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { activeBarn, api, sessionIdentity } from "../lib/api";
import OwnerTemporaryRequestHistory from "./OwnerTemporaryRequestHistory";

let mockUser;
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
  api.get.mockResolvedValue(response([]));
  api.post.mockResolvedValue({ status: 201, data: receipt });
});
afterEach(() => { sessionIdentity.set(null); activeBarn.clear(); });

test.each(["arrangement", "staff_review"])("one explicit %s submission confirms the exact pending ID in horse history", async mode => {
  let acknowledge;
  api.post.mockImplementation(() => new Promise(resolve => { acknowledge = resolve; }));
  api.get.mockResolvedValueOnce(response([])).mockResolvedValueOnce(response([receipt]));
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
  }, expect.objectContaining({ _expectedUser: "o1", _expectedBarn: "b1", _expectedSessionVersion: sessionIdentity.version() }));
  await act(async () => acknowledge({ status: 201, data: receipt }));
  expect(await screen.findByText("Request confirmed in history.")).toBeInTheDocument();
  expect(screen.getByText("Pending")).toBeInTheDocument();
  expect(api.get.mock.calls.map(([url]) => url)).toEqual([path, path]);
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
  api.get.mockResolvedValueOnce(response([])).mockResolvedValueOnce(response([{ ...receipt, id: "different" }]))
    .mockResolvedValueOnce(response([receipt]));
  mount();
  const region = await form();
  fill(region);
  submit(region);
  fireEvent.click(await screen.findByRole("button", { name: "Refresh request history" }));
  expect(await screen.findByText("Request confirmed in history.")).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(3);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test.each([true, false])("lost acknowledgement permits only a GET even with a matching row: %s", async matches => {
  api.post.mockRejectedValue(new Error("Connection lost"));
  api.get.mockResolvedValueOnce(response([])).mockResolvedValueOnce(response(matches ? [receipt] : []));
  mount();
  const region = await form();
  fill(region);
  submit(region);
  fireEvent.click(await screen.findByRole("button", { name: "Refresh request history" }));
  await screen.findByText(/could not confirm whether/i);
  expect(screen.queryByText("Request confirmed in history.")).toBeNull();
  expect(screen.queryByRole("button", { name: "Submit request" })).toBeNull();
  expect(api.get.mock.calls.map(([url]) => url)).toEqual([path, path]);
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
  api.get.mockRejectedValueOnce({ response: { status: 404 } });
  const view = mount();
  await screen.findByText(/aren't available/i);
  expect(screen.queryByRole("form")).toBeNull();
  view.unmount();
  mockUser = { ...mockUser, minor_status: "minor" };
  sessionIdentity.set(mockUser);
  mount();
  await screen.findByText("No temporary requests for this horse.");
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
  expect(api.get.mock.calls.map(([url]) => url)).toEqual([path, "/horses/rowan/temporary-requests"]);
});
