import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ServiceProviderDashboard from "./ServiceProviderDashboard";
import routes from "../../pages/__fixtures__/provider_visit_routes.json";
import { activeBarn, api } from "../../lib/api";
import { resetServiceRequestCapabilities } from "../../lib/serviceRequestCapabilities";

jest.mock("../../lib/api", () => ({
  ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() },
}));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockProvider }) }));
jest.mock("../../components/ProviderSuccessionPanel", () => () => null);
jest.mock("../../hooks/usePrivateAttachments", () => ({
  __esModule: true, default: () => ({ files: [], ready: true, busy: false, draftId: "d" }),
}));

const path = "/service-provider/temporary-requests";
const switchPath = "/temporary-requests/capabilities";
const title = "Approved temporary requests";
const request = {
  id: "synthetic-request", horse_id: "horse-1", horse_name: "Synthetic Juniper", kind: "service",
  requested: "Hoof check", instructions: "Use the east aisle.", phase: "upcoming", note: null,
  approved_arrangement: "Morning visit after turnout",
  approved_dates: { start_date: "2026-12-18", end_date: "2026-12-22" },
};
let mockProvider;
let read;
let switchRead;
const response = items => ({ data: { items } });
const dashboard = () => <MemoryRouter><ServiceProviderDashboard /></MemoryRouter>;
const panel = () => screen.findByRole("region", { name: title });
const refresh = region => fireEvent.click(within(region).getByRole("button", { name: /refresh/i }));
const refusal = status => Promise.reject({ response: { status, data: { detail: "Synthetic confidential detail" } } });

beforeEach(() => {
  jest.clearAllMocks();
  mockProvider = { id: "provider-1", role: "veterinarian", barn_id: "barn-1" };
  activeBarn.set("barn-1");
  resetServiceRequestCapabilities();
  switchRead = jest.fn().mockResolvedValue({ data: { available: true } });
  read = jest.fn().mockResolvedValue(response([request]));
  api.get.mockImplementation(async (url, config) => {
    if (url === path) return read(config);
    if (url === switchPath) return switchRead();
    if (url === "/service-provider/operating-center") return {
      data: { ...routes.successor_center, provider: mockProvider, handovers_enabled: false,
        counts: {}, entitlements: { capabilities: {} }, shared_horses: [] },
    };
    return response([]);
  });
});
afterEach(() => activeBarn.clear());

test.each([
  ["switched off", () => Promise.resolve({ data: { available: false } })],
  ["not there", () => refusal(404)],
  ["not answering", () => Promise.reject(new Error("Disconnected"))],
])("the dashboard shows nothing about temporary requests while the switch is %s", async (_state, answer) => {
  switchRead.mockImplementation(answer);
  render(dashboard());
  expect(await screen.findByText("Shared Context")).toBeInTheDocument();
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  expect(switchRead).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("region", { name: title })).toBeNull();
  expect(screen.queryByText(/temporary requests?/i)).toBeNull();
  expect(read).not.toHaveBeenCalled();
});

test("a feature switched off after the page loaded takes its panel away on the next read", async () => {
  render(dashboard());
  const region = await panel();
  await within(region).findByText(request.approved_arrangement);
  read.mockImplementationOnce(() => refusal(404));
  await act(async () => refresh(region));
  expect(screen.queryByRole("region", { name: title })).toBeNull();
  expect(screen.queryByText(/temporary requests?/i)).toBeNull();
});

test("the dashboard reads the provider projection and shows approved terms", async () => {
  read.mockResolvedValue(response([{ ...request, documents: [{ title: "Synthetic private document" }],
    decision: { reason: "Synthetic private reason" } }]));
  render(dashboard());
  const region = await panel();
  expect(await within(region).findByText(request.approved_arrangement)).toBeInTheDocument();
  expect(region).toHaveTextContent(request.horse_name);
  expect(region).toHaveTextContent(request.requested);
  expect(region).toHaveTextContent(request.instructions);
  for (const day of Object.values(request.approved_dates)) {
    expect(region.querySelector('time[datetime="' + day + '"]')).toBeInTheDocument();
  }
  expect(region).not.toHaveTextContent(/Synthetic private/);
  expect(read).toHaveBeenCalledWith(expect.objectContaining({ _expectedUser: "provider-1", _expectedBarn: "barn-1" }));
  expect(api.post).not.toHaveBeenCalled();
});

test("an approved list with no items shows the empty state", async () => {
  read.mockResolvedValue(response([]));
  render(dashboard());
  expect(await within(await panel()).findByText(/no approved temporary requests/i)).toBeInTheDocument();
});

test.each([403, 404])("a %s on refresh clears the preceding provider data", async status => {
  render(dashboard());
  const region = await panel();
  await within(region).findByText(request.approved_arrangement);
  read.mockImplementationOnce(() => refusal(status));
  await act(async () => refresh(region));
  expect(read).toHaveBeenCalledTimes(2);
  expect(screen.queryByText(request.approved_arrangement)).toBeNull();
  expect(screen.queryByText(/Synthetic confidential detail/)).toBeNull();
  expect(screen.queryByText(/no approved temporary requests/i)).toBeNull();
});

test.each(["account", "barn"])("a late refresh cannot restore rows after an %s switch", async dimension => {
  const view = render(dashboard());
  const region = await panel();
  await within(region).findByText(request.approved_arrangement);
  let finish;
  read.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  refresh(region);
  expect(read).toHaveBeenCalledTimes(2);
  if (dimension === "account") mockProvider = { ...mockProvider, id: "provider-2" };
  else activeBarn.set("barn-2");
  read.mockResolvedValue(response([]));
  view.rerender(dashboard());
  expect(screen.queryByText(request.approved_arrangement)).toBeNull();
  const current = await panel();
  await within(current).findByText(/no approved temporary requests/i);
  expect(read).toHaveBeenLastCalledWith(expect.objectContaining({
    _expectedUser: mockProvider.id, _expectedBarn: activeBarn.get(),
  }));
  await act(async () => finish(response([request])));
  expect(screen.queryByText(request.approved_arrangement)).toBeNull();
  expect(current).toHaveTextContent(/no approved temporary requests/i);
});

test("a failed read offers a read-only retry", async () => {
  read.mockRejectedValueOnce(new Error("Disconnected"));
  render(dashboard());
  const region = await panel();
  fireEvent.click(await within(region).findByRole("button", { name: /try again/i }));
  expect(await within(region).findByText(request.approved_arrangement)).toBeInTheDocument();
  expect(read).toHaveBeenCalledTimes(2);
  expect(api.post).not.toHaveBeenCalled();
});
