// FF-46-R002: two things the owner's service requests must not do. With service_menu off, the list of requests is the
// one read that says so (its 404 or 403), so whether this person may ask is read only after that list has answered.
// And a notice about one attempt does not stay beside the next: a send or a withdrawal tried again and saved, or
// another service chosen, clears it. Shapes as the server returns them (see OwnerProviderServices.test.jsx).
import React from "react";
import { act, render, screen, fireEvent, waitFor } from "@testing-library/react";
import OwnerProviderServices from "./OwnerProviderServices";
import { api } from "../lib/api";
import { toast } from "sonner";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, fmtDate: (d) => `date:${d}` }));
const mockConfig = {};
const mockCapture = () => () => true;
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => ({ capture: mockCapture, requestConfig: mockConfig }) }));

const HORSE = "h1";
const MINE = "/me/provider-service-requests";
const ELIGIBILITY = "/me/provider-service-requests/eligibility";
const MENU = "/provider-menus/p1";
const PROVIDERS = [{ id: "p1", name: "Dr Avery" }];
const service = (over = {}) => ({
  id: "psv_1", provider_user_id: "p1", seller_kind: "provider", seller_id: "p1", name: "Routine trim",
  description: "Trim and balance, all four feet.", location_type: "barn_visit", price_type: "fixed", price_cents: 8500,
  agreement_link: null, active: true, terms_version: 2, revision: 3,
  created_at: "2026-12-01T10:00:00+00:00", updated_at: "2026-12-02T10:00:00+00:00", terms: "Cancel 24 hours ahead.", ...over,
});
const SHOEING = service({ id: "psv_2", name: "Full set of shoes", description: "Four shoes, hot fitted.", price_cents: 18000 });
const NOTE = "Describe what you need; the provider reviews it like any request.";
const publicMenu = (services) => ({ provider: { id: "p1", name: "Dr Avery Vet" }, services, custom_request: { available: true, note: NOTE } });
const SNAPSHOT = { id: "psv_1", name: "Routine trim", location_type: "barn_visit", price_type: "fixed", price_cents: 8500,
  agreement_link: null, terms_version: 2, terms: "Cancel 24 hours ahead.", seller_kind: "provider", seller_id: "p1" };
const request = (over = {}) => ({
  id: "psr_1", provider_user_id: "p1", provider_name: "Dr Avery Vet", service_id: "psv_1", service: SNAPSHOT, custom_title: null,
  horse_id: HORSE, horse_name: "Bella", barn_id: "b1", requester_user_id: "o1", requester_name: "Olive Owner",
  details: null, status: "submitted", decision: null, revision: 1,
  created_at: "2026-12-05T09:00:00+00:00", updated_at: "2026-12-05T09:00:00+00:00", ...over,
});
const refused = (status, detail) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: { detail } } });
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
const reads = (route) => api.get.mock.calls.filter(([url]) => url === route).length;

let mine;         // the list's answer: rows, an Error, or a pending promise
let menuAnswer;
beforeEach(() => {
  jest.clearAllMocks(); api.post.mockReset();
  mine = []; menuAnswer = publicMenu([service(), SHOEING]);
  api.get.mockImplementation((url) => {
    if (url === MINE) {
      if (mine instanceof Promise) return mine;
      return mine instanceof Error ? Promise.reject(mine) : Promise.resolve({ data: { items: mine } });
    }
    if (url === ELIGIBILITY) return Promise.resolve({ data: { horse_id: HORSE, may_request: true } });
    if (url === MENU) return Promise.resolve({ data: menuAnswer });
    return Promise.reject(refused(404, "Not found"));
  });
});
const show = () => render(<OwnerProviderServices horseId={HORSE} providers={PROVIDERS} />);
const openMenu = async () => { fireEvent.click(await screen.findByTestId("owner-provider-services-open-p1")); return screen.findByTestId("owner-provider-menu"); };

describe("with service_menu off", () => {
  // The routes' own answer while the switch is off is 404 "Not found" (routes/provider_service_menu.py); a 403 is
  // taken the same way.
  test.each([[404, "Not found"], [403, "Not allowed"]])("the list's %i is the only read: whether this person may ask is not read", async (status, detail) => {
    mine = refused(status, detail);
    const { container } = show();
    await waitFor(() => expect(reads(MINE)).toBe(1));
    await act(settle);
    expect(container).toBeEmptyDOMElement();
    expect(reads(ELIGIBILITY)).toBe(0);
    expect(api.get).toHaveBeenCalledTimes(1);
    expect(api.post).not.toHaveBeenCalled();
  });
});

test("whether this person may ask is read once the list of requests has answered, not before", async () => {
  let answer;
  mine = new Promise((resolve) => { answer = resolve; });
  show();
  await waitFor(() => expect(reads(MINE)).toBe(1));
  await act(settle);
  expect(reads(ELIGIBILITY)).toBe(0);
  await act(async () => { answer({ data: { items: [] } }); });
  expect(await screen.findByTestId("owner-provider-services-ask")).toBeInTheDocument();
  expect(reads(ELIGIBILITY)).toBe(1);
  expect(api.get).toHaveBeenCalledWith(ELIGIBILITY, { ...mockConfig, params: { horse_id: HORSE } });
});

test("a send that could not be confirmed, sent again and saved: the notice about the first try is gone", async () => {
  show();
  await openMenu();
  fireEvent.click(screen.getByTestId("owner-provider-service-ask-psv_1"));
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  expect(await screen.findByTestId("owner-provider-request-notice")).toHaveTextContent("We couldn't confirm your request was sent.");
  await waitFor(() => expect(screen.getByTestId("owner-provider-request-send")).toBeEnabled());
  // The first try was not saved (the list read after it had no request). The same request sent again is saved.
  api.post.mockResolvedValueOnce({ data: request() });
  mine = [request()];
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  expect(await screen.findByTestId("owner-provider-request-psr_1")).toHaveTextContent("Routine trim");
  expect(toast.success).toHaveBeenCalledTimes(1);
  expect(screen.queryByTestId("owner-provider-request-notice")).toBeNull();
  expect(api.post.mock.calls[1][1].operation_id).toBe(api.post.mock.calls[0][1].operation_id);
});

test("a withdrawal that could not be confirmed, tried again and saved: the notice about the first try is gone", async () => {
  mine = [request()];
  show();
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  fireEvent.click(await screen.findByTestId("owner-provider-request-withdraw-psr_1"));
  expect(await screen.findByTestId("owner-provider-request-row-notice")).toHaveTextContent("We couldn't confirm the withdrawal.");
  await waitFor(() => expect(screen.getByTestId("owner-provider-request-withdraw-psr_1")).toBeEnabled());
  // The first try was not saved (the list read after it still had the request waiting). The second is.
  api.post.mockResolvedValueOnce({ data: request({ status: "withdrawn", revision: 2 }) });
  mine = [request({ status: "withdrawn", revision: 2, updated_at: "2026-12-06T09:00:00+00:00" })];
  fireEvent.click(screen.getByTestId("owner-provider-request-withdraw-psr_1"));
  await waitFor(() => expect(screen.getByTestId("owner-provider-request-psr_1")).toHaveTextContent("Withdrawn"));
  expect(screen.queryByTestId("owner-provider-request-row-notice")).toBeNull();
  expect(screen.queryByTestId("owner-provider-request-withdraw-psr_1")).toBeNull();
});

test("a refusal about a service that left the menu is gone once another service is chosen", async () => {
  show();
  await openMenu();
  fireEvent.click(screen.getByTestId("owner-provider-service-ask-psv_1"));
  // The provider took the trim off their menu meanwhile (core/provider_service_menu.py: 404 in these words).
  api.post.mockRejectedValueOnce(refused(404, "That service is not on this provider's menu."));
  menuAnswer = publicMenu([SHOEING]);
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  expect(await screen.findByTestId("owner-provider-request-notice")).toHaveTextContent("That service is not on this provider's menu.");
  await waitFor(() => expect(screen.queryByTestId("owner-provider-service-psv_1")).toBeNull());
  fireEvent.click(screen.getByTestId("owner-provider-service-ask-psv_2"));
  expect(screen.getByTestId("owner-provider-request-form")).toHaveTextContent("Ask Dr Avery Vet for Full set of shoes");
  expect(screen.queryByTestId("owner-provider-request-notice")).toBeNull();
});
