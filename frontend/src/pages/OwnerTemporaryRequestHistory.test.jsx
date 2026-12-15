import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../lib/api";
import { resetServiceRequestCapabilities } from "../lib/serviceRequestCapabilities";
import OwnerHorses from "./OwnerHorses";

let mockUser;
let mockBarn;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({
  ...jest.requireActual("../lib/api"), activeBarn: { get: () => mockBarn },
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn(), delete: jest.fn() },
}));
jest.mock("../components/TackSetupsCard", () => ({ TackSetupsCard: () => null }));
jest.mock("../components/EquipmentComparisonCard", () => () => null);
jest.mock("../components/TackLoansCard", () => () => null);
jest.mock("../components/OwnerTackCard", () => () => null);
jest.mock("../components/TackRecommendationsCard", () => ({ MyTackRecommendations: () => null }));
jest.mock("../components/RecurringSuppliesCard", () => ({ RecurringOrdersCard: () => null }));

const horses = [
  { id: "h1", name: "Synthetic Fern", owned: true },
  { id: "h2", name: "Synthetic Rowan", owned: true },
  { id: "ward", name: "Synthetic Ward", guarded: true },
  { id: "lease", name: "Synthetic Lease" },
];
const days = { start_date: "2026-12-20", end_date: "2026-12-27" };
const approved = { start_date: "2026-12-21", end_date: "2026-12-24" };
const row = {
  id: "request-1", horse_id: "h1", barn_id: "b1", status: "approved", requested_dates: days,
  requested: "Synthetic private service", documents: [{ title: "Synthetic private document" }],
  decision: { approved_dates: approved, reason: "Synthetic private decision" },
};
const reply = items => ({ data: { items } });
const history = id => "/horses/" + id + "/temporary-requests";
const switchPath = "/temporary-requests/capabilities";
let read;
let switchRead;
const page = () => <MemoryRouter><OwnerHorses /></MemoryRouter>;
const region = () => screen.findByRole("region", { name: "Temporary request history" });
const select = (panel, id) => fireEvent.change(within(panel).getByRole("combobox"), { target: { value: id } });

beforeEach(() => {
  jest.clearAllMocks();
  mockBarn = "b1";
  mockUser = { id: "o1", role: "horse_owner", barn_id: mockBarn };
  resetServiceRequestCapabilities();
  switchRead = jest.fn().mockResolvedValue({ data: { available: true } });
  read = jest.fn().mockResolvedValue(reply([row]));
  api.get.mockImplementation((url, config) => {
    if (url === "/owner/horses") return Promise.resolve(reply(horses));
    return url === switchPath ? switchRead() : read(url, config);
  });
});
afterEach(() => {
  for (const method of ["post", "put", "patch", "delete"]) expect(api[method]).not.toHaveBeenCalled();
});

test.each([
  ["switched off", () => Promise.resolve({ data: { available: false } })],
  ["not there", () => Promise.reject({ response: { status: 404 } })],
  ["not answering", () => Promise.reject(new Error("offline"))],
])("My Horses shows nothing about temporary requests while the switch is %s", async (_state, answer) => {
  switchRead.mockImplementation(answer);
  render(page());
  expect(await screen.findByRole("link", { name: "Synthetic Fern" })).toBeInTheDocument();
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  expect(switchRead).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("region", { name: "Temporary request history" })).toBeNull();
  expect(screen.queryByText(/temporary requests?/i)).toBeNull();
  expect(read).not.toHaveBeenCalled();
});

test("a person who owns no horse on the list sees no history, and the switch is not asked about", async () => {
  api.get.mockImplementation(url => (url === switchPath ? switchRead()
    : Promise.resolve(reply([{ id: "ward", name: "Synthetic Ward", guarded: true }]))));
  render(page());
  expect(await screen.findByRole("link", { name: "Synthetic Ward" })).toBeInTheDocument();
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  expect(switchRead).not.toHaveBeenCalled();
  expect(screen.queryByText(/temporary requests?/i)).toBeNull();
});

test.each([["care", { care: true }], ["training", { purpose: "training" }], ["health", { purpose: "health" }], ["requests", { purpose: "requests" }]])(
  "with the switch on, the %s page has no request history and does not ask about it", async (_page, props) => {
    render(<MemoryRouter><OwnerHorses {...props} /></MemoryRouter>);
    expect(await screen.findByRole("link", { name: "Synthetic Fern" })).toBeInTheDocument();
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
    expect(switchRead).not.toHaveBeenCalled();
    expect(screen.queryByRole("region", { name: "Temporary request history" })).toBeNull();
  });

test("choosing one owned horse reads it once and renders just its returned status and date ranges", async () => {
  render(page());
  const panel = await region();
  expect(within(panel).queryByRole("option", { name: "Synthetic Ward" })).toBeNull();
  expect(within(panel).queryByRole("option", { name: "Synthetic Lease" })).toBeNull();
  expect(read).not.toHaveBeenCalled();
  select(panel, "h1");
  expect(await within(panel).findByText("Approved")).toBeInTheDocument();
  expect(read.mock.calls).toEqual([[history("h1"), expect.objectContaining({ _expectedUser: "o1", _expectedBarn: "b1" })]]);
  expect(panel).toHaveTextContent("Requested dates");
  expect(panel).toHaveTextContent("Approved dates");
  for (const day of [...Object.values(days), ...Object.values(approved)]) {
    expect(panel.querySelector('time[datetime="' + day + '"]')).toBeInTheDocument();
  }
  expect(panel).not.toHaveTextContent("Synthetic private");
});

test("an empty result for the selected horse is shown as empty", async () => {
  read.mockResolvedValue(reply([]));
  render(page());
  const panel = await region();
  select(panel, "h2");
  expect(await within(panel).findByText(/no temporary requests/i)).toBeInTheDocument();
  expect(read.mock.calls.map(([url]) => url)).toEqual([history("h2")]);
});

test.each([403, 404])("a %s clears old history and withholds server details", async status => {
  render(page());
  const panel = await region();
  select(panel, "h1");
  await within(panel).findByText("Approved");
  read.mockRejectedValueOnce({ response: { status, data: { detail: "Synthetic private refusal" } } });
  select(panel, "h2");
  expect(await within(panel).findByText(/aren't available|unavailable/i)).toBeInTheDocument();
  expect(panel).not.toHaveTextContent(/Synthetic private|No temporary requests|2026-12-21/);
});

test.each(["horse", "account", "barn"])("a late response after switching %s never populates the current history", async dimension => {
  let finish;
  read.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  const view = render(page());
  let panel = await region();
  select(panel, "h1");
  expect(read).toHaveBeenCalledTimes(1);
  if (dimension === "account") mockUser = { ...mockUser, id: "o2" };
  if (dimension === "barn") mockBarn = "b2";
  if (dimension !== "horse") {
    view.rerender(page());
    panel = await region();
    expect(within(panel).getByRole("combobox")).toHaveValue("");
  }
  read.mockResolvedValue(reply([{ id: "pending-2", horse_id: "h2", barn_id: mockBarn, status: "pending", requested_dates: days }]));
  select(panel, "h2");
  await within(panel).findByText("Pending");
  await act(async () => finish(reply([row])));
  expect(panel).toHaveTextContent("Pending");
  expect(panel).not.toHaveTextContent(/Approved|2026-12-21/);
  expect(read.mock.calls.map(([url]) => url)).toEqual([history("h1"), history("h2")]);
});

test("a failed read can retry the same selected horse", async () => {
  read.mockRejectedValueOnce(new Error("unavailable"));
  render(page());
  const panel = await region();
  select(panel, "h1");
  fireEvent.click(await within(panel).findByRole("button", { name: /try again/i }));
  await within(panel).findByText("Approved");
  expect(read.mock.calls.map(([url]) => url)).toEqual([history("h1"), history("h1")]);
});
