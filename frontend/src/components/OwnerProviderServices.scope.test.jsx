// FF-46-R002: the owner side's service requests, when a read answers after the person, role or barn it was asked
// for has changed. Such an answer, or failure, is not used: not a provider's menu and not the list of requests.
// (A changed horse is the component's own half of the same check; OwnerProviderServices.test.jsx holds it.)
// The session hook is stood in for by its capture alone, so nothing here resets the component: each test looks only at
// what the late answer would have drawn. Shapes as the server returns them: GET /provider-menus/{id}
// (core.provider_service_menu.public_menu), GET /me/provider-service-requests and the withdraw route's answer
// (_request_view), and a server failure as the app's server sends it (status 500, a plain-text body).
import React from "react";
import { act, render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import OwnerProviderServices from "./OwnerProviderServices";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, fmtDate: (d) => `date:${d}` }));
const mockConfig = {};
let mockCurrent = true;   // false once the person, role or barn is no longer the one a read was asked for
const mockCapture = () => () => mockCurrent;
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => ({ capture: mockCapture, requestConfig: mockConfig }) }));

const HORSE = "h1";
const MINE = "/me/provider-service-requests";
const ELIGIBILITY = "/me/provider-service-requests/eligibility";
const MENU = "/provider-menus/p1";
const PROVIDERS = [{ id: "p1", name: "Dr Avery" }];
const NOTE = "Describe what you need; the provider reviews it like any request.";
const SERVICE = {
  id: "psv_1", provider_user_id: "p1", seller_kind: "provider", seller_id: "p1", name: "Routine trim",
  description: "Trim and balance, all four feet.", location_type: "barn_visit", price_type: "fixed", price_cents: 8500,
  agreement_link: null, active: true, terms_version: 2, revision: 3,
  created_at: "2026-12-01T10:00:00+00:00", updated_at: "2026-12-02T10:00:00+00:00", terms: "Cancel 24 hours ahead.",
};
const PUBLIC_MENU = { provider: { id: "p1", name: "Dr Avery Vet" }, services: [SERVICE], custom_request: { available: true, note: NOTE } };
const SNAPSHOT = { id: "psv_1", name: "Routine trim", location_type: "barn_visit", price_type: "fixed", price_cents: 8500,
  agreement_link: null, terms_version: 2, terms: "Cancel 24 hours ahead.", seller_kind: "provider", seller_id: "p1" };
const request = (over = {}) => ({
  id: "psr_1", provider_user_id: "p1", provider_name: "Dr Avery Vet", service_id: "psv_1", service: SNAPSHOT, custom_title: null,
  horse_id: HORSE, horse_name: "Bella", barn_id: "b1", requester_user_id: "o1", requester_name: "Olive Owner",
  details: "Front left is tender.", status: "submitted", decision: null, revision: 1,
  created_at: "2026-12-05T09:00:00+00:00", updated_at: "2026-12-05T09:00:00+00:00", ...over,
});
const WITHDRAWN = request({ status: "withdrawn", revision: 2, updated_at: "2026-12-06T09:00:00+00:00" });
const serverFailed = () => Object.assign(new Error("Request failed with status code 500"), { response: { status: 500, data: "Internal Server Error" } });
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
const held = () => { const read = {}; read.promise = new Promise((resolve, reject) => { read.resolve = resolve; read.reject = reject; }); return read; };
const listReads = () => api.get.mock.calls.filter(([url]) => url === MINE).length;
let menu;   // the menu route's answer: a promise
let list;   // the list's answers, in order; the last repeats
const serve = () => api.get.mockImplementation((url) => {
  if (url === MINE) return list.length > 1 ? list.shift() : list[0];
  if (url === ELIGIBILITY) return Promise.resolve({ data: { horse_id: HORSE, may_request: true } });
  if (url === MENU) return menu;
  return Promise.reject(Object.assign(new Error("Request failed with status code 404"), { response: { status: 404, data: { detail: "Not found" } } }));
});

beforeEach(() => {
  jest.clearAllMocks();
  mockCurrent = true;
  menu = Promise.resolve({ data: PUBLIC_MENU });
  list = [Promise.resolve({ data: { items: [request()] } })];
  serve();
});

async function openWithReadOut() {
  const read = held();
  menu = read.promise;
  render(<OwnerProviderServices horseId={HORSE} providers={PROVIDERS} />);
  fireEvent.click(await screen.findByTestId("owner-provider-services-open-p1"));
  expect(await screen.findByText("Loading services...")).toBeInTheDocument();
  return read;
}

test("a menu answered after the person, role or barn changed is not drawn", async () => {
  const read = await openWithReadOut();
  mockCurrent = false;
  await act(async () => { read.resolve({ data: PUBLIC_MENU }); await settle(); });
  expect(screen.queryByTestId("owner-provider-menu")).not.toBeInTheDocument();
  expect(screen.queryByText("Sold and provided by Dr Avery Vet, who reviews each request.")).not.toBeInTheDocument();
});

test("a menu read that fails after the person, role or barn changed says nothing", async () => {
  const read = await openWithReadOut();
  mockCurrent = false;
  await act(async () => { read.reject(serverFailed()); await settle(); });
  expect(screen.queryByTestId("owner-provider-menu-error")).not.toBeInTheDocument();
});

// The withdrawal is saved and reads the list; that read is still out when the person, role or barn changes.
async function withdrawnWithListReadOut() {
  const read = held();
  render(<OwnerProviderServices horseId={HORSE} providers={[]} />);
  expect(await screen.findByTestId("owner-provider-request-psr_1")).toHaveTextContent("Waiting for the provider");
  list = [read.promise];
  api.post.mockResolvedValueOnce({ data: WITHDRAWN });
  fireEvent.click(screen.getByTestId("owner-provider-request-withdraw-psr_1"));
  await waitFor(() => expect(listReads()).toBe(2));
  return read;
}

test("a list of requests answered after the person, role or barn changed is not put in place", async () => {
  const read = await withdrawnWithListReadOut();
  mockCurrent = false;
  await act(async () => { read.resolve({ data: { items: [WITHDRAWN, request({ id: "psr_7" })] } }); await settle(); });
  expect(screen.queryByTestId("owner-provider-request-psr_7")).not.toBeInTheDocument();
  expect(within(screen.getByTestId("owner-provider-request-psr_1")).queryByText("No longer open")).not.toBeInTheDocument();
});

test("a list read that fails after the person, role or barn changed does not mark the list as out of date", async () => {
  const read = await withdrawnWithListReadOut();
  mockCurrent = false;
  await act(async () => { read.reject(serverFailed()); await settle(); });
  expect(screen.queryByTestId("owner-provider-requests-stale")).not.toBeInTheDocument();
});
