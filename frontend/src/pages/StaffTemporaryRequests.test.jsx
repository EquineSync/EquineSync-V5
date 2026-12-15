import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Horses from "./Horses";
import { activeBarn, api } from "../lib/api";
import { resetServiceRequestCapabilities } from "../lib/serviceRequestCapabilities";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({
  ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn(), delete: jest.fn() },
}));
jest.mock("../lib/useSubscriptionUsage", () => ({ useSubscriptionUsage: () => ({ usage: null, refresh: jest.fn() }) }));
jest.mock("../components/UsageMeter", () => ({ UsageMeter: () => null }));
jest.mock("../components/QuickAddSheet", () => () => null);
jest.mock("./CareLedgerTab", () => ({ VisibilityTemplateDrawer: () => null }));

const horses = [
  { id: "fern", name: "Synthetic Fern", barn_id: "b1", status: "active" },
  { id: "rowan", name: "Synthetic Rowan", barn_id: "b1", status: "active" },
];
const row = { id: "req1", barn_id: "b1", horse_id: "fern", kind: "service", status: "pending", requested: "Synthetic hoof check",
  requested_dates: { start_date: "2026-12-20", end_date: "2026-12-25" }, requested_by: "private-requester",
  documents: [{ title: "private-document" }] };
const path = id => "/horses/" + id + "/temporary-requests";
const reply = items => ({ data: { items } });
const page = () => <MemoryRouter><Horses /></MemoryRouter>;
const panel = () => screen.findByRole("region", { name: "Temporary service requests" });
const select = (region, id) => fireEvent.change(within(region).getByLabelText("Horse"), { target: { value: id } });
const open = region => fireEvent.click(within(region).getByRole("button", { name: "View pending requests" }));
const switchPath = "/temporary-requests/capabilities";
let read;
let switchRead;
beforeEach(() => {
  jest.resetAllMocks();
  resetServiceRequestCapabilities();
  switchRead = jest.fn().mockResolvedValue({ data: { available: true } });
  activeBarn.set("b1");
  mockUser = { id: "staff1", role: "barn_manager", barn_id: "b1" };
  read = jest.fn().mockResolvedValue(reply([row]));
  api.get.mockImplementation((url, config) => {
    if (url === "/horses") return Promise.resolve({ data: horses.map(horse => ({ ...horse, barn_id: activeBarn.get() })) });
    if (url === switchPath) return switchRead();
    if (url.endsWith("/temporary-requests")) return read(url, config);
    return Promise.resolve({ data: [] });
  });
});
afterEach(() => {
  for (const verb of ["post", "put", "patch", "delete"]) expect(api[verb]).not.toHaveBeenCalled();
  activeBarn.clear();
});

test.each(["barn_manager", "trainer", "groom"].flatMap(role => [
  [role, "switched off", () => Promise.resolve({ data: { available: false } })],
  [role, "not there", () => Promise.reject({ response: { status: 404 } })],
  [role, "not answering", () => Promise.reject(new Error("offline"))],
]))("the horse directory shows %s nothing about temporary requests while the switch is %s", async (role, _state, answer) => {
  mockUser.role = role;
  switchRead.mockImplementation(answer);
  render(page());
  expect(await screen.findByText("Synthetic Fern")).toBeInTheDocument();
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  expect(switchRead).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("region", { name: "Temporary service requests" })).toBeNull();
  expect(screen.queryByText(/temporary (service )?requests?/i)).toBeNull();
  expect(read).not.toHaveBeenCalled();
});

test.each(["barn_manager", "groom"])("%s explicitly reads one horse's pending service requests without decision controls", async role => {
  mockUser.role = role;
  read.mockResolvedValue(reply([row, { ...row, id: "approved", status: "approved", requested: "Decided service" },
    { ...row, id: "care", kind: "care_change", requested: "Care edit" }]));
  render(page());
  const region = await panel();
  expect(read).not.toHaveBeenCalled();
  select(region, "fern");
  expect(read).not.toHaveBeenCalled();
  open(region);
  expect(await within(region).findByText(row.requested)).toBeInTheDocument();
  for (const date of Object.values(row.requested_dates)) expect(region.querySelector('time[datetime="' + date + '"]')).toBeInTheDocument();
  expect(region).not.toHaveTextContent(/Decided service|Care edit|private-requester|private-document/);
  expect(within(region).queryByRole("button", { name: /approve|decide|decline|withdraw/i })).toBeNull();
  expect(read.mock.calls).toEqual([[path("fern"), expect.objectContaining({ _expectedUser: "staff1", _expectedBarn: "b1" })]]);
});

test.each([403, 404])("a %s refresh clears the earlier list and withholds the response detail", async status => {
  render(page());
  const region = await panel();
  select(region, "fern"); open(region);
  await within(region).findByText(row.requested);
  read.mockRejectedValueOnce({ response: { status, data: { detail: "Synthetic private reason" } } });
  fireEvent.click(within(region).getByRole("button", { name: "Refresh requests" }));
  await within(region).findByText(/aren't available|unavailable/i);
  expect(region).not.toHaveTextContent(/Synthetic hoof check|private reason|No pending service requests/);
  expect(read.mock.calls.map(([url]) => url)).toEqual([path("fern"), path("fern")]);
});

test("empty and failed reads stay distinct and retry reads the same horse", async () => {
  read.mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce(reply([]));
  render(page());
  const region = await panel();
  select(region, "rowan"); open(region);
  fireEvent.click(await within(region).findByRole("button", { name: "Try again" }));
  expect(await within(region).findByText(/no pending service requests/i)).toBeInTheDocument();
  expect(read.mock.calls.map(([url]) => url)).toEqual([path("rowan"), path("rowan")]);
});

test.each(["horse", "account", "barn"])("a late response after changing %s cannot populate the current panel", async dimension => {
  let finish;
  read.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  const view = render(page());
  let region = await panel();
  select(region, "fern"); open(region);
  expect(read).toHaveBeenCalledTimes(1);
  if (dimension === "account") mockUser = { ...mockUser, id: "staff2" };
  if (dimension === "barn") activeBarn.set("b2");
  if (dimension !== "horse") {
    view.rerender(page());
    region = await panel();
    expect(within(region).getByLabelText("Horse")).toHaveValue("");
  }
  select(region, "rowan");
  expect(read).toHaveBeenCalledTimes(1);
  read.mockResolvedValueOnce(reply([]));
  open(region);
  await within(region).findByText(/no pending service requests/i);
  await act(async () => finish(reply([row])));
  expect(region).not.toHaveTextContent(row.requested);
  expect(read.mock.calls.map(([url]) => url)).toEqual([path("fern"), path("rowan")]);
  expect(read).toHaveBeenLastCalledWith(path("rowan"), expect.objectContaining({ _expectedUser: mockUser.id, _expectedBarn: activeBarn.get() }));
});

test.each([{ horse_id: "rowan" }, { barn_id: "b2" }])("a response with a mismatched scope is never shown", async mismatch => {
  read.mockResolvedValueOnce(reply([{ ...row, ...mismatch }]));
  render(page());
  const region = await panel();
  select(region, "fern"); open(region);
  expect(await within(region).findByRole("alert")).toBeInTheDocument();
  expect(region).not.toHaveTextContent(row.requested);
});
