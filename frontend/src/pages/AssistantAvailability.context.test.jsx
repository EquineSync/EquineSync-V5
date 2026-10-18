import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
import HorseProfile from "./HorseProfile";
import AdminDashboard from "./admin/AdminDashboard";
import { api } from "../lib/api";

let mockUser;
let mockBarn = "barn-a";
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), delete: jest.fn() }, activeBarn: { get: () => mockBarn }, fmtDate: x => x, money: x => x }));
jest.mock("../lib/recoveryLifecycle", () => ({ registerRecoveryLifecycle: () => () => {} }));
jest.mock("../hooks/useProtectedDraft", () => () => ({}));
jest.mock("../components/CuratedTimeline", () => () => null);
jest.mock("../components/HorseOwnerUpdates", () => () => null);
jest.mock("../components/LeaseeGrantsPanel", () => () => null);
jest.mock("../components/HorseLedgerAccessPanel", () => () => null);
jest.mock("../components/StallRestPanel", () => () => null);
jest.mock("../components/HorseFeedPanel", () => () => null);
jest.mock("../components/HorseIdentityPanel", () => () => null);
jest.mock("./CareLedgerTab", () => ({ horseId }) => <h2>Existing care records: {horseId}</h2>);
jest.mock("../components/OperationalProofPanel", () => () => null);
jest.mock("./admin/AdminKpiCards", () => () => null);
jest.mock("./admin/AdminSubscriptionHealth", () => () => null);
jest.mock("./admin/AdminActivityFeed", () => () => null);

const horse = id => ({ id, name: id, status: "active" });
const horsePage = () => <MemoryRouter initialEntries={["/horses/horse-a"]}><NavigateHorse /><Routes><Route path="/horses/:id" element={<HorseProfile />} /></Routes></MemoryRouter>;
function NavigateHorse() { const navigate = useNavigate(); return <button onClick={() => navigate("/horses/horse-b")}>Other horse</button>; }
beforeEach(() => {
  jest.clearAllMocks(); mockBarn = "barn-a"; mockUser = { id: "manager", role: "barn_manager", barn_id: "barn-a" };
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/horses/horse-a" ? horse("horse-a") : [] }));
});

test("real horse page offers disclosure only after its exact record loads; opening it adds no reads or writes", async () => {
  let resolveHorse; api.get.mockImplementation(url => url === "/horses/horse-a" ? new Promise(resolve => { resolveHorse = resolve; }) : Promise.resolve({ data: [] }));
  render(horsePage()); expect(screen.queryByRole("button", { name: /Horse Intelligence/ })).toBeNull();
  await act(async () => resolveHorse({ data: horse("horse-a") }));
  const requests = api.get.mock.calls.slice();
  fireEvent.click(screen.getByRole("button", { name: /Horse Intelligence/ }));
  expect(api.get.mock.calls).toEqual(requests);
  fireEvent.click(screen.getByRole("link", { name: /Review this horse/ }));
  expect(await screen.findByRole("heading", { name: "Existing care records: horse-a" })).toBeInTheDocument();
  expect(api.get.mock.calls).toEqual(requests);
  for (const method of [api.post, api.put, api.delete]) expect(method).not.toHaveBeenCalled();
});

test.each(["denied", "wrong-record"])("%s horse result exposes no assistant action or manual target", async mode => {
  api.get.mockImplementation(url => url === "/horses/horse-a" ? mode === "denied" ? Promise.reject(new Error("403")) : Promise.resolve({ data: horse("foreign-horse") }) : Promise.resolve({ data: [] }));
  render(horsePage()); await act(async () => {});
  expect(screen.queryByRole("button", { name: /Horse Intelligence/ })).toBeNull();
  expect(screen.queryByRole("link", { name: /Review this horse/ })).toBeNull();
});

test("a late previous-horse result cannot expose availability for the new record", async () => {
  const pending = {};
  api.get.mockImplementation(url => url.startsWith("/horses/") ? new Promise(resolve => { pending[url] = resolve; }) : Promise.resolve({ data: [] }));
  render(horsePage()); fireEvent.click(screen.getByRole("button", { name: "Other horse" }));
  await act(async () => pending["/horses/horse-a"]({ data: horse("horse-a") }));
  expect(screen.queryByRole("button", { name: /Horse Intelligence/ })).toBeNull();
  await act(async () => pending["/horses/horse-b"]({ data: horse("horse-b") }));
  fireEvent.click(screen.getByRole("button", { name: /Horse Intelligence/ }));
  expect(screen.getByRole("link", { name: /Review this horse/ })).toHaveAttribute("href", "/horses/horse-b?tab=care");
});

test("an opened horse action disappears on role loss before any new response", async () => {
  const view = render(horsePage()); fireEvent.click(await screen.findByRole("button", { name: /Horse Intelligence/ }));
  mockUser = { ...mockUser, role: "rider" }; api.get.mockImplementation(() => new Promise(() => {})); view.rerender(horsePage());
  expect(screen.queryByRole("button", { name: /Horse Intelligence/ })).toBeNull();
  expect(screen.queryByRole("link", { name: /Review this horse/ })).toBeNull();
});

test("real platform dashboard disclosure uses reports permission and adds no request", async () => {
  mockUser = { ...mockUser, platform_role: "super_admin" };
  api.get.mockResolvedValue({ data: { platform_role: "super_admin", sections: ["dashboard", "reports"] } });
  const view = render(<MemoryRouter><AdminDashboard /></MemoryRouter>);
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(4)); await act(async () => {});
  fireEvent.click(screen.getByRole("button", { name: /Founder Executive/ }));
  expect(screen.getByRole("link", { name: "Review platform reports" })).toHaveAttribute("href", "/admin/portal/reports");
  expect(api.get).toHaveBeenCalledTimes(4);
  for (const method of [api.post, api.put, api.delete]) expect(method).not.toHaveBeenCalled();
  mockUser = { ...mockUser, platform_role: null }; view.rerender(<MemoryRouter><AdminDashboard /></MemoryRouter>);
  expect(screen.queryByRole("button", { name: /Founder Executive/ })).toBeNull();
  expect(screen.queryByRole("link", { name: "Review platform reports" })).toBeNull();
});
