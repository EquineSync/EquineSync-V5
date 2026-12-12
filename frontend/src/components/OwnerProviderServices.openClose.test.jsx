// FF-46-R002: the owner side's service requests, as the person opens, closes and reopens providers' services. A menu
// shown is the answer to the latest read; what was typed or refused for one provider is not carried to the next. Shapes
// as the server returns them: GET /provider-menus/{id} (core.provider_service_menu.public_menu), the request route's
// own 409 at the waiting-request cap, GET /me/provider-service-requests (the requester's requests, every horse) and
// GET /me/provider-service-requests/eligibility (request_eligibility: {horse_id, may_request: true}).
import React from "react";
import { act, render, screen, fireEvent, waitFor, within } from "@testing-library/react";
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
const menuOf = (id, name, services) => ({ provider: { id, name }, services, custom_request: { available: true, note: NOTE } });
const FIRST_MENU = menuOf("p1", "Dr Avery Vet", [service("p1")]);
// The same menu after the provider edited the service: its name and revision moved.
const FIRST_MENU_EDITED = menuOf("p1", "Dr Avery Vet",
  [service("p1", { name: "Routine trim and balance", revision: 4, updated_at: "2026-12-09T10:00:00+00:00" })]);
const SECOND_MENU = menuOf("p2", "Sam Smith Farrier",
  [service("p2", { id: "psv_9", name: "Shoeing", description: "Four shoes, hot fitted.", price_cents: 14000 })]);
const FIRST_SHOWN = "Sold and provided by Dr Avery Vet, who reviews each request.";
const SECOND_SHOWN = "Sold and provided by Sam Smith Farrier, who reviews each request.";
const refused = (status, detail) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: { detail } } });
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
const held = () => { const read = {}; read.promise = new Promise((resolve, reject) => { read.resolve = resolve; read.reject = reject; }); return read; };
// Each menu route answers its reads in order; the last answer repeats.
let menus;
let mine;
const serve = () => api.get.mockImplementation((url) => {
  if (url === MINE) return Promise.resolve({ data: { items: mine } });
  if (url === ELIGIBILITY) return Promise.resolve({ data: { horse_id: HORSE, may_request: true } });
  if (menus[url]) return menus[url].length > 1 ? menus[url].shift() : menus[url][0];
  return Promise.reject(refused(404, "Not found"));
});
const menuReads = (url) => api.get.mock.calls.filter(([asked]) => asked === url).length;
const show = () => render(<OwnerProviderServices horseId={HORSE} providers={PROVIDERS} />);
const tap = async (providerId) => fireEvent.click(await screen.findByTestId(`owner-provider-services-open-${providerId}`));

beforeEach(() => {
  jest.clearAllMocks();
  mine = [];
  menus = { [MENU_1]: [Promise.resolve({ data: FIRST_MENU })], [MENU_2]: [Promise.resolve({ data: SECOND_MENU })] };
  serve();
});

test("a provider closed and opened again shows its newer read; the earlier read failing late changes nothing", async () => {
  const first = held();
  menus[MENU_1] = [first.promise, Promise.resolve({ data: FIRST_MENU })];
  show();
  await tap("p1");
  expect(await screen.findByText("Loading services...")).toBeInTheDocument();
  await tap("p1");                                              // Close services, with the first read still out
  await waitFor(() => expect(screen.queryByText("Loading services...")).not.toBeInTheDocument());
  await tap("p1");
  expect(await screen.findByTestId("owner-provider-menu")).toHaveTextContent(FIRST_SHOWN);
  fireEvent.click(screen.getByTestId("owner-provider-custom-open"));
  fireEvent.change(screen.getByTestId("owner-provider-request-title"), { target: { value: "Pre-purchase help" } });
  expect(menuReads(MENU_1)).toBe(2);
  await act(async () => { first.reject(new Error("Network Error")); await settle(); });   // the first read never got an answer
  expect(screen.getByTestId("owner-provider-menu")).toHaveTextContent(FIRST_SHOWN);
  expect(screen.queryByTestId("owner-provider-menu-error")).not.toBeInTheDocument();
  expect(screen.getByTestId("owner-provider-request-title")).toHaveValue("Pre-purchase help");
  expect(menuReads(MENU_1)).toBe(2);
});

test("a provider opened again after another shows its newer read; the earlier read answering late does not replace it", async () => {
  const first = held();
  menus[MENU_1] = [first.promise, Promise.resolve({ data: FIRST_MENU_EDITED })];
  show();
  await tap("p1");
  expect(await screen.findByText("Loading services...")).toBeInTheDocument();
  await tap("p2");
  expect(await screen.findByTestId("owner-provider-menu")).toHaveTextContent(SECOND_SHOWN);
  await tap("p1");
  await waitFor(() => expect(screen.getByTestId("owner-provider-menu")).toHaveTextContent(FIRST_SHOWN));
  expect(screen.getByTestId("owner-provider-service-psv_1")).toHaveTextContent("Routine trim and balance");
  await act(async () => { first.resolve({ data: FIRST_MENU }); await settle(); });   // answered before the edit, heard after it
  expect(screen.getByTestId("owner-provider-service-psv_1")).toHaveTextContent("Routine trim and balance");
  expect(menuReads(MENU_1)).toBe(2);
});

test("a provider closed and opened again shows its newer read; the earlier read answering late does not replace it", async () => {
  const first = held();
  menus[MENU_1] = [first.promise, Promise.resolve({ data: FIRST_MENU_EDITED })];
  show();
  await tap("p1");
  expect(await screen.findByText("Loading services...")).toBeInTheDocument();
  await tap("p1");                                              // Close services, with the first read still out
  await waitFor(() => expect(screen.queryByText("Loading services...")).not.toBeInTheDocument());
  await tap("p1");
  expect(await screen.findByTestId("owner-provider-menu")).toHaveTextContent("Routine trim and balance");
  await act(async () => { first.resolve({ data: FIRST_MENU }); await settle(); });   // the menu as it was before the edit
  expect(screen.getByTestId("owner-provider-menu")).toHaveTextContent("Routine trim and balance");
  expect(screen.queryByText("Loading services...")).not.toBeInTheDocument();
  expect(menuReads(MENU_1)).toBe(2);
});

test("opening another provider shows Loading, not the first provider's menu, until its own read answers", async () => {
  const second = held();
  menus[MENU_2] = [second.promise];
  show();
  await tap("p1");
  expect(await screen.findByTestId("owner-provider-menu")).toHaveTextContent(FIRST_SHOWN);
  await tap("p2");
  expect(screen.getByText("Loading services...")).toBeInTheDocument();
  expect(screen.queryByTestId("owner-provider-menu")).not.toBeInTheDocument();
  expect(screen.queryByText("Routine trim")).not.toBeInTheDocument();
  await act(async () => { second.resolve({ data: SECOND_MENU }); await settle(); });
  expect(screen.getByTestId("owner-provider-menu")).toHaveTextContent(SECOND_SHOWN);
});

test("a refusal for one provider's request is not shown under the next provider's menu", async () => {
  // Twenty waiting requests with this provider, for another horse: the list holds them, this horse's section lists none.
  mine = Array.from({ length: 20 }, (_, index) => ({
    id: `psr_${index + 10}`, provider_user_id: "p1", provider_name: "Dr Avery Vet", service_id: null, service: null,
    custom_title: `Help ${index + 1}`, horse_id: "h2", horse_name: "Comet", barn_id: "b1", requester_user_id: "o1",
    requester_name: "Olive Owner", details: "As discussed.", status: "submitted", decision: null, revision: 1,
    created_at: "2026-12-05T09:00:00+00:00", updated_at: "2026-12-05T09:00:00+00:00",
  }));
  const CAP = "You have 20 requests waiting with this provider; withdraw one or wait for a decision.";
  api.post.mockRejectedValueOnce(refused(409, CAP));
  show();
  await tap("p1");
  fireEvent.click(await screen.findByTestId("owner-provider-service-ask-psv_1"));
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  expect(await screen.findByTestId("owner-provider-request-notice")).toHaveTextContent(CAP);
  await waitFor(() => expect(screen.getByTestId("owner-provider-services-open-p2")).toBeEnabled());
  await tap("p2");
  expect(await screen.findByTestId("owner-provider-menu")).toHaveTextContent(SECOND_SHOWN);
  expect(screen.queryByTestId("owner-provider-request-notice")).not.toBeInTheDocument();
  expect(screen.queryByText(CAP)).not.toBeInTheDocument();
  expect(screen.queryByTestId("owner-provider-request-form")).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a custom request typed for one provider is not offered to the next: the form closes and starts empty", async () => {
  show();
  await tap("p1");
  fireEvent.click(await screen.findByTestId("owner-provider-custom-open"));
  expect(screen.getByTestId("owner-provider-request-form")).toHaveTextContent("A custom request to Dr Avery Vet");
  fireEvent.change(screen.getByTestId("owner-provider-request-title"), { target: { value: "Pre-purchase help" } });
  fireEvent.change(screen.getByTestId("owner-provider-request-details"), { target: { value: "Vetting on Friday." } });
  await tap("p2");
  expect(await screen.findByTestId("owner-provider-menu")).toHaveTextContent(SECOND_SHOWN);
  expect(screen.queryByTestId("owner-provider-request-form")).not.toBeInTheDocument();
  expect(screen.queryByDisplayValue("Pre-purchase help")).not.toBeInTheDocument();
  fireEvent.click(screen.getByTestId("owner-provider-custom-open"));
  expect(screen.getByTestId("owner-provider-request-form")).toHaveTextContent("A custom request to Sam Smith Farrier");
  expect(screen.getByTestId("owner-provider-request-title")).toHaveValue("");
  expect(screen.getByTestId("owner-provider-request-details")).toHaveValue("");
  expect(api.post).not.toHaveBeenCalled();
});

test("Close services closes the open menu and reads nothing more", async () => {
  show();
  await tap("p1");
  expect(await screen.findByTestId("owner-provider-menu")).toHaveTextContent(FIRST_SHOWN);
  const button = screen.getByTestId("owner-provider-services-open-p1");
  expect(button).toHaveTextContent("Close services");
  expect(button).toHaveAttribute("aria-expanded", "true");
  fireEvent.click(button);
  await waitFor(() => expect(screen.queryByTestId("owner-provider-menu")).not.toBeInTheDocument());
  await act(async () => { await settle(); });
  expect(screen.queryByText("Loading services...")).not.toBeInTheDocument();
  expect(screen.queryByTestId("owner-provider-menu")).not.toBeInTheDocument();
  expect(button).toHaveTextContent("Services from Dr Avery");
  expect(button).toHaveAttribute("aria-expanded", "false");
  expect(menuReads(MENU_1)).toBe(1);
});

// A provider's sign-up takes any string as full_name, a blank one too (routes/auth.py MarketplaceSignupBody), and
// public_menu sends it as it is. Such a provider's visits carry their email as the name (core.provider_visits.plan: full_name or email).
const unnamed = (menu) => ({ ...menu, provider: { ...menu.provider, name: "" } });

test("a menu whose provider has a blank name on file is headed by the open provider's name from its visit, not another provider's", async () => {
  menus[MENU_2] = [Promise.resolve({ data: unnamed(SECOND_MENU) })];
  render(<OwnerProviderServices horseId={HORSE} providers={[PROVIDERS[0], { id: "p2", name: "sam@smithfarrier.example" }]} />);
  await tap("p2");
  expect(await screen.findByTestId("owner-provider-menu")).toHaveTextContent("Sold and provided by sam@smithfarrier.example, who reviews each request.");
  fireEvent.click(screen.getByTestId("owner-provider-custom-open"));
  expect(screen.getByTestId("owner-provider-request-form")).toHaveTextContent("A custom request to sam@smithfarrier.example");
  expect(screen.getByTestId("owner-provider-menu")).not.toHaveTextContent("Dr Avery");
});

test("a menu read answered after Close services draws nothing", async () => {
  const first = held();
  menus[MENU_1] = [first.promise];
  show();
  await tap("p1");
  expect(await screen.findByText("Loading services...")).toBeInTheDocument();
  await tap("p1");                                              // Close services, with the read still out
  await waitFor(() => expect(screen.queryByText("Loading services...")).not.toBeInTheDocument());
  await act(async () => { first.resolve({ data: FIRST_MENU }); await settle(); });
  expect(screen.queryByTestId("owner-provider-menu")).not.toBeInTheDocument();
  expect(screen.queryByText("Routine trim")).not.toBeInTheDocument();
  expect(screen.queryByText("Loading services...")).not.toBeInTheDocument();
  expect(screen.getByTestId("owner-provider-services-open-p1")).toHaveTextContent("Services from Dr Avery");
});

test("a provider opened again waits for its new read: an answer that arrived while it was closed is not shown", async () => {
  const first = held();
  const second = held();
  menus[MENU_1] = [first.promise, second.promise];
  show();
  await tap("p1");
  expect(await screen.findByText("Loading services...")).toBeInTheDocument();
  await tap("p1");                                              // Close services, with the first read still out
  await act(async () => { first.resolve({ data: FIRST_MENU }); await settle(); });   // it answers while closed
  await tap("p1");
  expect(screen.getByText("Loading services...")).toBeInTheDocument();
  expect(screen.queryByTestId("owner-provider-menu")).not.toBeInTheDocument();
  await act(async () => { second.resolve({ data: FIRST_MENU_EDITED }); await settle(); });
  expect(screen.getByTestId("owner-provider-menu")).toHaveTextContent("Routine trim and balance");
  expect(menuReads(MENU_1)).toBe(2);
});

test("a menu that could not be loaded says so, and Try again reads it again", async () => {
  const second = held();
  // The app server's own failure: status 500 with a plain-text body.
  const failed = held();
  menus[MENU_1] = [failed.promise, second.promise];
  show();
  await tap("p1");
  await act(async () => {
    failed.reject(Object.assign(new Error("Request failed with status code 500"), { response: { status: 500, data: "Internal Server Error" } }));
    await settle();
  });
  const line = screen.getByTestId("owner-provider-menu-error");
  expect(line).toHaveTextContent("This provider's services could not be loaded. Try again.");
  expect(screen.queryByTestId("owner-provider-menu")).not.toBeInTheDocument();
  fireEvent.click(within(line).getByRole("button", { name: "Try again" }));
  expect(screen.getByText("Loading services...")).toBeInTheDocument();   // the failure line gives way while the read is out
  expect(screen.queryByTestId("owner-provider-menu-error")).not.toBeInTheDocument();
  await act(async () => { second.resolve({ data: FIRST_MENU }); await settle(); });
  expect(screen.getByTestId("owner-provider-menu")).toHaveTextContent(FIRST_SHOWN);
  expect(screen.queryByTestId("owner-provider-menu-error")).not.toBeInTheDocument();
  expect(menuReads(MENU_1)).toBe(2);
});

test("a send refused because the menus were switched off reads the list, and no menu after it", async () => {
  show();
  await tap("p1");
  fireEvent.click(await screen.findByTestId("owner-provider-service-ask-psv_1"));
  // Switched off meanwhile: every route answers 404 "Not found" (routes/provider_service_menu._enabled).
  api.post.mockRejectedValueOnce(refused(404, "Not found"));
  api.get.mockImplementation((url) => {
    if (url === MENU_1 || url === MENU_2 || url === MINE || url === ELIGIBILITY) return Promise.reject(refused(404, "Not found"));
    return Promise.reject(refused(404, "Not found"));
  });
  const listBefore = api.get.mock.calls.filter(([url]) => url === MINE).length;
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  await waitFor(() => expect(screen.queryByTestId("owner-provider-services")).not.toBeInTheDocument());
  await act(async () => { await settle(); });
  expect(api.get.mock.calls.filter(([url]) => url === MINE).length).toBe(listBefore + 1);
  expect(menuReads(MENU_1)).toBe(1);   // the one that opened it: nothing is asked once the list said it is off
  expect(api.post).toHaveBeenCalledTimes(1);
});
