// FF-46-R002: the owner side's service requests, when a horse has visits from more than one provider. A menu read
// answers for the provider it was asked about; by then the person may have opened another provider's services. Shapes
// as the server returns them: GET /provider-menus/{id} (core.provider_service_menu.public_menu) and
// GET /me/provider-service-requests/eligibility (request_eligibility: {horse_id, may_request: true}).
import React from "react";
import { act, render, screen, fireEvent } from "@testing-library/react";
import OwnerProviderServices from "./OwnerProviderServices";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, fmtDate: (d) => `date:${d}` }));
const mockConfig = {};
const mockCapture = () => () => true;
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => ({ capture: mockCapture, requestConfig: mockConfig }) }));

const HORSE = "h1";
const MINE = "/me/provider-service-requests";
const ELIGIBILITY = "/me/provider-service-requests/eligibility";
const MENU_1 = "/provider-menus/p1";
const MENU_2 = "/provider-menus/p2";
const PROVIDERS = [{ id: "p1", name: "Dr Avery" }, { id: "p2", name: "Sam Smith" }];
const NOTE = "Describe what you need; the provider reviews it like any request.";
const service = (providerId, over = {}) => ({
  id: "psv_1", provider_user_id: providerId, seller_kind: "provider", seller_id: providerId, name: "Routine trim",
  description: "Trim and balance, all four feet.", location_type: "barn_visit", price_type: "fixed", price_cents: 8500,
  agreement_link: null, active: true, terms_version: 2, revision: 3,
  created_at: "2026-12-01T10:00:00+00:00", updated_at: "2026-12-02T10:00:00+00:00", terms: "Cancel 24 hours ahead.", ...over,
});
const FIRST_MENU = { provider: { id: "p1", name: "Dr Avery Vet" }, services: [service("p1")], custom_request: { available: true, note: NOTE } };
const SECOND_MENU = {
  provider: { id: "p2", name: "Sam Smith Farrier" },
  services: [service("p2", { id: "psv_9", name: "Shoeing", description: "Four shoes, hot fitted.", price_cents: 14000 })],
  custom_request: { available: true, note: NOTE },
};
const SECOND_SHOWN = "Sold and provided by Sam Smith Farrier, who reviews each request.";
const refused = (status, detail) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: { detail } } });
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
// The first provider's menu read stays out until the test answers it.
let first;
const serve = () => api.get.mockImplementation((url) => {
  if (url === MINE) return Promise.resolve({ data: { items: [] } });
  if (url === ELIGIBILITY) return Promise.resolve({ data: { horse_id: HORSE, may_request: true } });
  if (url === MENU_1) return first.promise;
  if (url === MENU_2) return Promise.resolve({ data: SECOND_MENU });
  return Promise.reject(refused(404, "Not found"));
});
// Opens the first provider's services, then the second's before the first read has answered; the second answers.
const openSecondWhileFirstIsOut = async () => {
  render(<OwnerProviderServices horseId={HORSE} providers={PROVIDERS} />);
  fireEvent.click(await screen.findByTestId("owner-provider-services-open-p1"));
  expect(await screen.findByText("Loading services...")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("owner-provider-services-open-p2"));
  expect(await screen.findByTestId("owner-provider-menu")).toHaveTextContent(SECOND_SHOWN);
  expect(api.get.mock.calls.filter(([url]) => url === MENU_1)).toHaveLength(1);
  expect(api.get.mock.calls.filter(([url]) => url === MENU_2)).toHaveLength(1);
};
const secondStillShown = () => {
  expect(screen.getByTestId("owner-provider-menu")).toHaveTextContent(SECOND_SHOWN);
  expect(screen.getByTestId("owner-provider-service-psv_9")).toHaveTextContent("Shoeing");
  expect(screen.queryByTestId("owner-provider-service-psv_1")).not.toBeInTheDocument();
  expect(screen.queryByText("Loading services...")).not.toBeInTheDocument();
  expect(screen.getByTestId("owner-provider-services-open-p2")).toHaveTextContent("Close services");
  expect(screen.getByTestId("owner-provider-services-open-p1")).toHaveTextContent("Services from Dr Avery");
};

beforeEach(() => {
  jest.clearAllMocks();
  first = {};
  first.promise = new Promise((resolve, reject) => { first.resolve = resolve; first.reject = reject; });
  serve();
});

test("a menu that answers late, for a provider no longer open, leaves the open provider's menu showing", async () => {
  await openSecondWhileFirstIsOut();
  await act(async () => { first.resolve({ data: FIRST_MENU }); await settle(); });
  secondStillShown();
  expect(screen.queryByText(/Dr Avery Vet/)).not.toBeInTheDocument();
});

test("a menu read that fails late, for a provider no longer open, leaves the open provider's menu showing and says nothing", async () => {
  await openSecondWhileFirstIsOut();
  await act(async () => { first.reject(refused(404, "Provider not found")); await settle(); });
  secondStillShown();
  expect(screen.queryByTestId("owner-provider-menu-error")).not.toBeInTheDocument();
  expect(screen.queryByText(/Provider not found/)).not.toBeInTheDocument();
});
