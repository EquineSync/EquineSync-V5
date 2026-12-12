// FF-46-R002: the owner side's service requests, when the section hides while a send is out and is listed again.
// "Try again" on the out-of-date line can be pressed while a send is out. If its list read is refused (404: the server
// that answered it has service_menu off, as during a deploy) the section hides with the send still out. The send's own
// answer comes next and reads the list again; if that read is answered, the section is back, and the person can use it
// while the earlier send is still finishing.
// Shapes as the server returns them: GET /provider-menus/{id} (core.provider_service_menu.public_menu),
// GET /me/provider-service-requests, its eligibility read, and request_service's refusal for a service that has left
// the menu (404 in these words). A send with no answer is the request library's own error, with no response.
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
const MENU = "/provider-menus/p1";
const SEND = "/provider-menus/p1/requests";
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
// The owner's own request row, as a saved send and the list of requests both return it
// (core.provider_service_menu._request_view): the request for the trim.
const row = (over = {}) => ({
  id: "psr_1", provider_user_id: "p1", provider_name: "Dr Avery Vet", service_id: "psv_1", custom_title: null,
  service: { id: "psv_1", name: "Routine trim", location_type: "barn_visit", price_type: "fixed", price_cents: 8500,
    agreement_link: null, terms_version: 2, terms: "Cancel 24 hours ahead.", seller_kind: "provider", seller_id: "p1" },
  horse_id: HORSE, horse_name: "Bella", barn_id: "b1", requester_user_id: "o1", requester_name: "Olive Owner",
  details: null, status: "submitted", decision: null, revision: 1,
  created_at: "2026-12-05T09:00:00+00:00", updated_at: "2026-12-05T09:00:00+00:00", ...over,
});
// A request for the shoes this person sent earlier, still waiting for the provider.
const WAITING_ROW = row({ id: "psr_7", service_id: "psv_2",
  service: { id: "psv_2", name: "Full set of shoes", location_type: "barn_visit", price_type: "fixed", price_cents: 18000,
    agreement_link: null, terms_version: 2, terms: "Cancel 24 hours ahead.", seller_kind: "provider", seller_id: "p1" } });
const refused = (status, detail) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: { detail } } });
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
const reads = (route) => api.get.mock.calls.filter(([url]) => url === route).length;
const held = () => { const read = {}; read.promise = new Promise((resolve, reject) => { read.resolve = resolve; read.reject = reject; }); return read; };

let mine;          // the list's answer: rows, an Error, or a pending promise
let menuAnswers;   // the menu's answers in order: a menu, or a pending promise; the last one repeats
beforeEach(() => {
  jest.clearAllMocks(); api.post.mockReset();
  mine = []; menuAnswers = [publicMenu([service(), SHOEING])];
  api.get.mockImplementation((url) => {
    if (url === MINE) {
      if (mine instanceof Promise) return mine;
      return mine instanceof Error ? Promise.reject(mine) : Promise.resolve({ data: { items: mine } });
    }
    if (url === ELIGIBILITY) return Promise.resolve({ data: { horse_id: HORSE, may_request: true } });
    if (url === MENU) {
      const next = menuAnswers.length > 1 ? menuAnswers.shift() : menuAnswers[0];
      return next instanceof Promise ? next : Promise.resolve({ data: next });
    }
    return Promise.reject(refused(404, "Not found"));
  });
});
const openMenu = async () => { fireEvent.click(await screen.findByTestId("owner-provider-services-open-p1")); return screen.findByTestId("owner-provider-menu"); };

// The trim is asked for; that first try gets no answer, and neither does the list read after it, so the out-of-date
// line shows. The same request is sent again, and Try again is pressed while it is out. Try again's list read is
// refused with 404, so the section hides with that send still out. Returns the send, for the test to answer.
const hiddenMidSend = async () => {
  const { container } = render(<OwnerProviderServices horseId={HORSE} providers={PROVIDERS} />);
  await openMenu();
  fireEvent.click(screen.getByTestId("owner-provider-service-ask-psv_1"));
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  mine = new Error("Network Error");
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  const stale = await screen.findByTestId("owner-provider-requests-stale");
  await waitFor(() => expect(screen.getByTestId("owner-provider-request-send")).toBeEnabled());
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

test("a send from before the section hid, still reading the menu, does not release a newer send", async () => {
  const post = await hiddenMidSend();
  // The provider took the trim off their menu. The earlier send is refused for that, reads the list (answered, so the
  // section is back) and then reads the menu, which stays out.
  const earlierMenuRead = held();
  mine = []; menuAnswers = [earlierMenuRead.promise, publicMenu([SHOEING])];
  await act(async () => { post.reject(refused(404, "That service is not on this provider's menu.")); });
  expect(await screen.findByTestId("owner-provider-services-ask")).toBeInTheDocument();
  await waitFor(() => expect(reads(MENU)).toBe(2));

  // The person opens the provider again, asks for the shoes and sends; that send is out.
  await openMenu();
  fireEvent.click(await screen.findByTestId("owner-provider-service-ask-psv_2"));
  const newer = held();
  api.post.mockReturnValueOnce(newer.promise);
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
  expect(screen.getByTestId("owner-provider-request-send")).toBeDisabled();

  // The earlier send's menu read answers, and that send ends. The newer one is still out.
  await act(async () => { earlierMenuRead.resolve({ data: publicMenu([SHOEING]) }); await settle(); });
  const button = screen.getByTestId("owner-provider-request-send");
  expect(button).toHaveTextContent("Sending...");
  expect(button).toBeDisabled();
  // The button is disabled, so nobody can press it. The form is submitted directly to show the gate itself holds.
  fireEvent.submit(screen.getByTestId("owner-provider-request-form"));
  await act(settle);
  expect(api.post).toHaveBeenCalledTimes(3);
});

// On screen nothing could go wrong here even before the fix: while a withdrawal is out every button that writes is
// disabled, because they follow "Withdrawing...". What the earlier send did free was the gate underneath, the one
// thing that stops a second write when a button is not disabled. This test holds that gate on its own.
test("a send from before the section hid, still reading the menu, does not free the gate a newer withdrawal holds", async () => {
  mine = [WAITING_ROW];
  const post = await hiddenMidSend();
  // The provider took the trim off their menu. The earlier send is refused for that, reads the list (answered, so the
  // section is back with the waiting request) and then reads the menu, which stays out.
  const earlierMenuRead = held();
  mine = [WAITING_ROW]; menuAnswers = [earlierMenuRead.promise, publicMenu([SHOEING])];
  await act(async () => { post.reject(refused(404, "That service is not on this provider's menu.")); });
  expect(await screen.findByTestId("owner-provider-request-psr_7")).toBeInTheDocument();
  await waitFor(() => expect(reads(MENU)).toBe(2));

  // The person opens the provider again and starts on a custom request, then withdraws the waiting one; that is out.
  await openMenu();
  fireEvent.click(await screen.findByTestId("owner-provider-custom-open"));
  fireEvent.change(screen.getByTestId("owner-provider-request-title"), { target: { value: "Check a loose shoe" } });
  fireEvent.change(screen.getByTestId("owner-provider-request-details"), { target: { value: "Near hind, since Tuesday." } });
  const withdrawal = held();
  api.post.mockReturnValueOnce(withdrawal.promise);
  fireEvent.click(screen.getByTestId("owner-provider-request-withdraw-psr_7"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
  expect(api.post.mock.calls[2][0]).toBe(`${MINE}/psr_7/withdraw`);

  // The earlier send's menu read answers, and that send ends. The withdrawal is still out, so nothing else is sent.
  await act(async () => { earlierMenuRead.resolve({ data: publicMenu([SHOEING]) }); await settle(); });
  expect(screen.getByTestId("owner-provider-request-withdraw-psr_7")).toHaveTextContent("Withdrawing...");
  expect(screen.getByTestId("owner-provider-request-send")).toBeDisabled();
  // Send is disabled, so nobody can press it. The form is submitted directly to show the gate itself holds.
  fireEvent.submit(screen.getByTestId("owner-provider-request-form"));
  await act(settle);
  expect(api.post).toHaveBeenCalledTimes(3);
});

test("a request whose answer was lost keeps its id while the section is hidden, so sending it again unchanged is still the same request", async () => {
  const post = await hiddenMidSend();
  // The send out when the section hid gets no answer either. The list read after it is answered, so the section is back.
  mine = [];
  await act(async () => { post.reject(new Error("Network Error")); });
  expect(await screen.findByTestId("owner-provider-services-ask")).toBeInTheDocument();
  await act(settle);

  // The person opens the provider again and sends the same request, unchanged.
  await openMenu();
  fireEvent.click(await screen.findByTestId("owner-provider-service-ask-psv_1"));
  api.post.mockResolvedValueOnce({ data: row() });
  mine = [row()];
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
  const [first, second, third] = api.post.mock.calls;
  expect(first[0]).toBe(SEND);
  expect(first[1].operation_id).toEqual(expect.any(String));
  expect(second).toEqual(first);   // the retry before the section hid: the same request, the same id
  expect(third).toEqual(first);    // and after it was listed again
  expect(await screen.findByTestId("owner-provider-request-psr_1")).toHaveTextContent("Routine trim");
});
