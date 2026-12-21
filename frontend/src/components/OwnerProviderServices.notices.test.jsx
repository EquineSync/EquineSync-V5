// FF-46-R002: three things the owner's service requests must not do. With service_menu off, the list of requests is
// the one read that says so (its 404), so whether this person may ask is read only after that list has answered.
// A notice about one attempt does not stay beside the next: a send or a withdrawal tried again and saved, or another
// service chosen, clears it. And a section hidden by a refused list read, then listed again within one send, comes
// back with no provider open and no menu drawn. Shapes as the server returns them (see OwnerProviderServices.test.jsx).
import React from "react";
import { act, render, screen, fireEvent, waitFor, within } from "@testing-library/react";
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

// A 403 before the route is reached: the account is held for review, or a platform admin rejected it (core/auth.py,
// PENDING_REFUSAL). lib/api.js passes this one on to the caller.
const UNDER_REVIEW = "Your account is awaiting review. You will be able to use this once it is approved.";

describe("when the first list of requests is refused", () => {
  // With service_menu off the routes answer 404 "Not found" (routes/provider_service_menu.py). Either way nothing is
  // drawn and nothing more is asked.
  test.each([[404, "Not found"], [403, UNDER_REVIEW]])("the list's %i is the only read: whether this person may ask is not read", async (status, detail) => {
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
  const withdrawn = request({ status: "withdrawn", revision: 2, updated_at: "2026-12-06T09:00:00+00:00" });
  api.post.mockResolvedValueOnce({ data: withdrawn });
  mine = [withdrawn];
  fireEvent.click(screen.getByTestId("owner-provider-request-withdraw-psr_1"));
  await waitFor(() => expect(screen.getByTestId("owner-provider-request-psr_1")).toHaveTextContent("No longer open"));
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

test("a withdrawal refused because the list no longer shows the request keeps the server's words on screen", async () => {
  // A guardian's request lapses while the page is open (core.provider_service_menu._still_theirs): the withdrawal is
  // refused, and the list read after it leaves the request out. No provider to ask, so nothing else is on the section.
  mine = [request()];
  render(<OwnerProviderServices horseId={HORSE} providers={[]} />);
  const withdraw = await screen.findByTestId("owner-provider-request-withdraw-psr_1");
  api.post.mockRejectedValueOnce(refused(409, "Only your own waiting request can be withdrawn."));
  mine = [];
  fireEvent.click(withdraw);
  const said = await screen.findByTestId("owner-provider-request-gone-notice");
  expect(said).toHaveTextContent("Only your own waiting request can be withdrawn. That request is no longer listed here.");
  expect(screen.queryByTestId("owner-provider-request-psr_1")).toBeNull();
  expect(screen.queryByTestId("owner-provider-requests")).toBeNull();
  expect(reads(MINE)).toBe(2);
});

test("a list read again that is refused with 403 hides the section, as a 404 does", async () => {
  mine = [request()];
  const { container } = show();
  const withdraw = await screen.findByTestId("owner-provider-request-withdraw-psr_1");
  // A platform admin rejected the account meanwhile: the withdrawal is refused, and so is the list read after it.
  api.post.mockRejectedValueOnce(refused(403, UNDER_REVIEW));
  mine = refused(403, UNDER_REVIEW);
  fireEvent.click(withdraw);
  await waitFor(() => expect(container).toBeEmptyDOMElement());
  expect(reads(MINE)).toBe(2);
  expect(api.post).toHaveBeenCalledTimes(1);
});

// "Try again" on the out-of-date line can be pressed while a send is out. If its list read is then refused (404: the
// server that answered it has service_menu off, as during a deploy) the section hides, with the send still out. The
// send's own answer comes next and reads the list again; if that read is answered, the section is back.
const held = () => { const read = {}; read.promise = new Promise((resolve, reject) => { read.resolve = resolve; read.reject = reject; }); return read; };
const hiddenMidSend = async () => {
  const { container } = show();
  await openMenu();
  fireEvent.click(screen.getByTestId("owner-provider-service-ask-psv_1"));
  // A first try gets no answer, and neither does the list read after it: the out-of-date line shows.
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  mine = new Error("Network Error");
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  const stale = await screen.findByTestId("owner-provider-requests-stale");
  await waitFor(() => expect(screen.getByTestId("owner-provider-request-send")).toBeEnabled());
  // The same request is sent again, and Try again is pressed while it is out.
  const post = held(); const list = held();
  api.post.mockReturnValueOnce(post.promise);
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  mine = list.promise;
  fireEvent.click(within(stale).getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(reads(MINE)).toBe(3));
  await act(async () => { list.reject(refused(404, "Not found")); });
  expect(container).toBeEmptyDOMElement();
  return post;
};
const closedProvider = () => {
  const button = screen.getByTestId("owner-provider-services-open-p1");
  expect(button).toHaveTextContent("Services from Dr Avery");
  expect(button).toHaveAttribute("aria-expanded", "false");
  return button;
};

test("hidden mid-send and listed again after the send was refused for a service gone from the menu: no menu is drawn with no provider open", async () => {
  const post = await hiddenMidSend();
  // The provider took the trim off their menu; the list read after that refusal is answered.
  mine = []; menuAnswer = publicMenu([SHOEING]);
  await act(async () => { post.reject(refused(404, "That service is not on this provider's menu.")); });
  expect(await screen.findByTestId("owner-provider-services-ask")).toBeInTheDocument();
  await act(settle);
  const button = closedProvider();
  expect(screen.queryByTestId("owner-provider-menu")).toBeNull();
  expect(screen.queryByTestId("owner-provider-request-form")).toBeNull();
  expect(screen.queryByTestId("owner-provider-request-notice")).toBeNull();
  expect(screen.queryByTestId("owner-provider-menu-error")).toBeNull();
  // Opening the provider shows its menu as it is now.
  fireEvent.click(button);
  expect(await screen.findByTestId("owner-provider-service-psv_2")).toBeInTheDocument();
  expect(screen.queryByTestId("owner-provider-service-psv_1")).toBeNull();
  expect(screen.getByTestId("owner-provider-services-open-p1")).toHaveTextContent("Close services");
});

test("hidden mid-send and listed again after the send was saved: the request is listed and no provider is open", async () => {
  const post = await hiddenMidSend();
  mine = [request()];
  await act(async () => { post.resolve({ data: request() }); });
  expect(await screen.findByTestId("owner-provider-request-psr_1")).toHaveTextContent("Routine trim");
  expect(await screen.findByTestId("owner-provider-services-ask")).toBeInTheDocument();
  await act(settle);
  closedProvider();
  expect(screen.queryByText("Loading services...")).toBeNull();
  expect(screen.queryByTestId("owner-provider-menu")).toBeNull();
  expect(toast.success).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledTimes(2);
});
