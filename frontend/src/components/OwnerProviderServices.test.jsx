// FF-46-R002: the owner side's service requests, from a horse's provider visits. Shapes as the server returns them:
// GET /provider-menus/{id} (core.provider_service_menu.public_menu), POST .../requests and GET/withdraw under
// /me/provider-service-requests (_request_view: the request without the fields in its _NEVER_SHOWN), and
// GET /me/provider-service-requests/eligibility (request_eligibility: {horse_id, may_request: true}, or the request
// route's own refusal).
import React from "react";
import { act, render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import OwnerProviderServices from "./OwnerProviderServices";
import { api } from "../lib/api";
import { toast } from "sonner";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, fmtDate: (d) => `date:${d}` }));
const mockConfig = {};
let mockCurrent = true;
const mockCapture = () => () => mockCurrent;
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => ({ capture: mockCapture, requestConfig: mockConfig }) }));

const HORSE = "h1";
const MINE = "/me/provider-service-requests";
const ELIGIBILITY = "/me/provider-service-requests/eligibility";
const MENU = "/provider-menus/p1";
const PROVIDERS = [{ id: "p1", name: "Dr Avery" }, { id: "p2", name: "Sam Smith" }];
const service = (over = {}) => ({
  id: "psv_1", provider_user_id: "p1", seller_kind: "provider", seller_id: "p1", name: "Routine trim",
  description: "Trim and balance, all four feet.", location_type: "barn_visit", price_type: "fixed", price_cents: 8500,
  agreement_link: "https://example.test/agreement", active: true, terms_version: 2, revision: 3,
  created_at: "2026-12-01T10:00:00+00:00", updated_at: "2026-12-02T10:00:00+00:00", terms: "Cancel 24 hours ahead.", ...over,
});
const NOTE = "Describe what you need; the provider reviews it like any request.";
const publicMenu = (services = [service()]) => ({ provider: { id: "p1", name: "Dr Avery Vet" }, services, custom_request: { available: true, note: NOTE } });
const SNAPSHOT = { id: "psv_1", name: "Routine trim", location_type: "barn_visit", price_type: "fixed", price_cents: 8500,
  agreement_link: "https://example.test/agreement", terms_version: 2, terms: "Cancel 24 hours ahead.", seller_kind: "provider", seller_id: "p1" };
const request = (over = {}) => ({
  id: "psr_1", provider_user_id: "p1", provider_name: "Dr Avery Vet", service_id: "psv_1", service: SNAPSHOT, custom_title: null,
  horse_id: HORSE, horse_name: "Bella", barn_id: "b1", requester_user_id: "o1", requester_name: "Olive Owner",
  details: "Front left is tender.", status: "submitted", decision: null, revision: 1,
  created_at: "2026-12-05T09:00:00+00:00", updated_at: "2026-12-05T09:00:00+00:00", ...over,
});
const refused = (status, detail) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: { detail } } });
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
let mine;
let menuAnswer;
let eligibility;   // by horse id: an answer, an Error, or a pending promise
const serve = () => api.get.mockImplementation((url, config) => {
  if (url === MINE) return mine instanceof Error ? Promise.reject(mine) : Promise.resolve({ data: { items: mine } });
  if (url === ELIGIBILITY) {
    const answer = eligibility[config?.params?.horse_id];
    if (answer instanceof Promise) return answer;
    return answer instanceof Error ? Promise.reject(answer) : Promise.resolve({ data: answer });
  }
  if (url === MENU) return menuAnswer instanceof Error ? Promise.reject(menuAnswer) : Promise.resolve({ data: menuAnswer });
  return Promise.reject(refused(404, "Not found"));
});
const show = () => render(<OwnerProviderServices horseId={HORSE} providers={PROVIDERS} />);
const openMenu = async () => { fireEvent.click(await screen.findByTestId("owner-provider-services-open-p1")); return screen.findByTestId("owner-provider-menu"); };

beforeEach(() => {
  jest.clearAllMocks(); mockCurrent = true; mine = []; menuAnswer = publicMenu();
  eligibility = { [HORSE]: { horse_id: HORSE, may_request: true } };
  serve();
});

test("with service_menu off, or before a first good answer, nothing shows", async () => {
  for (const failure of [refused(404, "Not found"), refused(403), refused(500), new Error("Network Error")]) {
    mine = failure;
    const { container, unmount } = show();
    await waitFor(() => expect(api.get).toHaveBeenCalledWith(MINE, mockConfig));
    await settle();
    expect(container).toBeEmptyDOMElement();
    unmount();
  }
});

test("an answer for someone who has since changed is dropped", async () => {
  let answer;
  api.get.mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
  const { container } = show();
  mockCurrent = false;
  answer({ data: { items: [request()] } });
  await settle();
  expect(container).toBeEmptyDOMElement();
});

test("asks whether this person may request for this horse, with the session's request config", async () => {
  show();
  expect(await screen.findByTestId("owner-provider-services-ask")).toHaveTextContent("Request a Service");
  expect(api.get).toHaveBeenCalledWith(ELIGIBILITY, { ...mockConfig, params: { horse_id: HORSE } });
});

test("says who can send one: an adult owner or co-owner, or a minor owner's guardian", async () => {
  show();
  expect(await screen.findByTestId("owner-provider-services")).toHaveTextContent("The horse's adult owner or co-owner can send one, and so can a minor owner's guardian.");
});

test("a request that ended without an answer says it is no longer open, with nothing left to withdraw", async () => {
  mine = [request({ status: "withdrawn", revision: 2 })];
  show();
  const row = await screen.findByTestId("owner-provider-request-psr_1");
  expect(row).toHaveTextContent("No longer open");
  expect(within(row).queryByRole("button", { name: "Withdraw" })).toBeNull();
});

// The server's words for each person the request route refuses (core/provider_service_menu.py _requester_allowed
// and _requester_horse): a lessee, staff or a guardian whose link doesn't stand get "Horse not found", a minor owner
// and a provider a 403.
test.each([
  ["a lessee, a staff member or a guardian whose link doesn't stand (404)", () => refused(404, "Horse not found")],
  ["a minor owner (403)", () => refused(403, "A minor's request is made by their guardian.")],
  ["a provider (403)", () => refused(403, "A provider does not request a provider's services here.")],
  ["no answer", () => new Error("Network Error")],
  ["a server failure", () => refused(500, "Internal Server Error")],
  ["an answer without may_request", () => ({ horse_id: HORSE })],
  ["may_request not exactly true", () => ({ horse_id: HORSE, may_request: "true" })],
])("%s: no form and, with no requests of their own, nothing at all", async (_label, answer) => {
  eligibility = { [HORSE]: answer() };
  const { container } = show();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(ELIGIBILITY, expect.anything()));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(MINE, mockConfig));
  await act(settle);
  expect(container).toBeEmptyDOMElement();
  expect(screen.queryByTestId("owner-provider-services-open-p1")).toBeNull();
});

test("someone the read refuses still sees their own earlier request for this horse, without the form", async () => {
  eligibility = { [HORSE]: refused(404, "Horse not found") };
  mine = [request()];
  show();
  expect(await screen.findByTestId("owner-provider-request-psr_1")).toBeInTheDocument();
  await act(settle);
  expect(screen.queryByTestId("owner-provider-services-ask")).toBeNull();
  expect(screen.queryByTestId("owner-provider-services-open-p1")).toBeNull();
});

test("another horse starts from no, and a late yes for the earlier horse is not applied", async () => {
  let earlier;
  eligibility = { [HORSE]: new Promise((resolve) => { earlier = resolve; }), h2: refused(404, "Horse not found") };
  mine = [request(), request({ id: "psr_2", horse_id: "h2" })];
  const { rerender } = show();
  await screen.findByTestId("owner-provider-request-psr_1");
  rerender(<OwnerProviderServices horseId="h2" providers={PROVIDERS} />);
  await screen.findByTestId("owner-provider-request-psr_2");
  await act(async () => { earlier({ data: { horse_id: HORSE, may_request: true } }); await settle(); });
  expect(screen.queryByTestId("owner-provider-services-ask")).toBeNull();
  expect(api.get).toHaveBeenCalledWith(ELIGIBILITY, { ...mockConfig, params: { horse_id: "h2" } });
});

test("with no provider to ask (no visit yet, or provider visits off), an owner's own requests still list with Withdraw", async () => {
  mine = [request()];
  render(<OwnerProviderServices horseId={HORSE} providers={[]} />);
  expect(await screen.findByTestId("owner-provider-request-psr_1")).toHaveTextContent("Routine trim");
  expect(screen.getByTestId("owner-provider-request-withdraw-psr_1")).toBeInTheDocument();
  await act(settle);
  expect(screen.queryByTestId("owner-provider-services-ask")).toBeNull();
});

test("with no provider to ask and no requests of their own, nothing shows", async () => {
  const { container } = render(<OwnerProviderServices horseId={HORSE} providers={[]} />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(ELIGIBILITY, expect.anything()));
  await act(settle);
  expect(container).toBeEmptyDOMElement();
});

test("another horse starts from no while its own read is waiting", async () => {
  let later;
  eligibility = { [HORSE]: { horse_id: HORSE, may_request: true }, h2: new Promise((resolve) => { later = resolve; }) };
  mine = [request({ id: "psr_2", horse_id: "h2" })];
  const { rerender } = show();
  await screen.findByTestId("owner-provider-services-ask");
  rerender(<OwnerProviderServices horseId="h2" providers={PROVIDERS} />);
  await screen.findByTestId("owner-provider-request-psr_2");
  expect(screen.queryByTestId("owner-provider-services-ask")).toBeNull();
  await act(async () => { later({ data: { horse_id: "h2", may_request: true } }); await settle(); });
  expect(screen.getByTestId("owner-provider-services-ask")).toBeInTheDocument();
});

test("offers each provider's services and opens a menu as the server gives it", async () => {
  show();
  expect(await screen.findByTestId("owner-provider-services")).toHaveTextContent("A request doesn't book a visit or charge anything");
  expect(screen.getByTestId("owner-provider-services-open-p2")).toHaveTextContent("Services from Sam Smith");
  const menu = await openMenu();
  expect(api.get).toHaveBeenCalledWith(MENU, mockConfig);
  expect(menu).toHaveTextContent("Sold and provided by Dr Avery Vet, who reviews each request.");
  const offered = screen.getByTestId("owner-provider-service-psv_1");
  expect(offered).toHaveTextContent("Routine trim");
  expect(offered).toHaveTextContent("Barn visit · $85 fixed price");
  expect(offered).toHaveTextContent("Terms (version 2)");
  expect(offered).toHaveTextContent("Cancel 24 hours ahead.");
  expect(within(offered).getByRole("link", { name: "Open the agreement" })).toHaveAttribute("href", "https://example.test/agreement");
  expect(menu).toHaveTextContent(NOTE);
});

test("an empty menu still offers the custom request", async () => {
  menuAnswer = publicMenu([]);
  show();
  await openMenu();
  expect(screen.getByTestId("owner-provider-menu-empty")).toHaveTextContent("You can still make a custom request.");
  expect(screen.getByTestId("owner-provider-custom-open")).toBeInTheDocument();
});

test("a provider the server no longer shows reads in the server's words", async () => {
  menuAnswer = refused(404, "Provider not found");
  show();
  fireEvent.click(await screen.findByTestId("owner-provider-services-open-p1"));
  expect(await screen.findByTestId("owner-provider-menu-error")).toHaveTextContent("Provider not found");
});

test("asks for a service once for a double click, with an operation id", async () => {
  show();
  await openMenu();
  fireEvent.click(screen.getByTestId("owner-provider-service-ask-psv_1"));
  fireEvent.change(screen.getByTestId("owner-provider-request-details"), { target: { value: " Front left is tender. " } });
  api.post.mockResolvedValue({ data: request() });
  mine = [request()];
  const send = screen.getByTestId("owner-provider-request-send");
  act(() => { fireEvent.click(send); expect(send).toBeEnabled(); fireEvent.click(send); });
  await screen.findByTestId("owner-provider-request-psr_1");
  expect(api.post).toHaveBeenCalledTimes(1);
  const [url, body, config] = api.post.mock.calls[0];
  expect(url).toBe(`${MENU}/requests`);
  expect(config).toBe(mockConfig);
  expect(body).toEqual({ horse_id: HORSE, service_id: "psv_1", details: "Front left is tender.", operation_id: expect.any(String) });
  expect(toast.success).toHaveBeenCalledWith("Request sent. It doesn't book a visit or charge anything.");
  expect(screen.queryByTestId("owner-provider-request-form")).toBeNull();
});

test("a custom request needs what is needed and its details", async () => {
  show();
  await openMenu();
  fireEvent.click(screen.getByTestId("owner-provider-custom-open"));
  const send = screen.getByTestId("owner-provider-request-send");
  expect(send).toBeDisabled();
  fireEvent.change(screen.getByTestId("owner-provider-request-title"), { target: { value: "Pre-purchase help" } });
  expect(send).toBeDisabled();
  fireEvent.change(screen.getByTestId("owner-provider-request-details"), { target: { value: "A second opinion on a sale horse." } });
  api.post.mockResolvedValue({ data: request({ service_id: null, service: null, custom_title: "Pre-purchase help" }) });
  fireEvent.click(send);
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][1]).toEqual({ horse_id: HORSE, custom_title: "Pre-purchase help", details: "A second opinion on a sale horse.", operation_id: expect.any(String) });
});

test("a refusal shows the server's words; the request is not kept for a retry", async () => {
  show();
  await openMenu();
  fireEvent.click(screen.getByTestId("owner-provider-service-ask-psv_1"));
  api.post.mockRejectedValueOnce(refused(409, "You have 20 requests waiting with this provider; withdraw one or wait for a decision."));
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  expect(await screen.findByTestId("owner-provider-request-notice")).toHaveTextContent("You have 20 requests waiting with this provider; withdraw one or wait for a decision.");
  api.post.mockResolvedValue({ data: request() });
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].operation_id).not.toBe(api.post.mock.calls[0][1].operation_id);
});

test("a send refused after the read said yes (the horse changed hands, or an age was recorded) shows the server's words", async () => {
  show();
  await openMenu();
  fireEvent.click(screen.getByTestId("owner-provider-service-ask-psv_1"));
  for (const [status, detail] of [[403, "A minor's request is made by their guardian."], [404, "Horse not found"]]) {
    api.post.mockRejectedValueOnce(refused(status, detail));
    fireEvent.click(screen.getByTestId("owner-provider-request-send"));
    await waitFor(() => expect(screen.getByTestId("owner-provider-request-notice")).toHaveTextContent(detail));
  }
});

test("an unclear send is never sent again on its own; an explicit retry of the same request reuses its operation id", async () => {
  show();
  await openMenu();
  fireEvent.click(screen.getByTestId("owner-provider-service-ask-psv_1"));
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  const reads = () => api.get.mock.calls.filter(([url]) => url === MINE).length;
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  expect(await screen.findByTestId("owner-provider-request-notice")).toHaveTextContent("We couldn't confirm your request was sent. Check your requests below. Sending it again unchanged won't make a second request.");
  await waitFor(() => expect(reads()).toBe(2));
  expect(api.post).toHaveBeenCalledTimes(1);
  api.post.mockRejectedValueOnce(refused(502));
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].operation_id).toBe(api.post.mock.calls[0][1].operation_id);
  // A changed request is a different one.
  await screen.findByTestId("owner-provider-request-notice");
  fireEvent.change(screen.getByTestId("owner-provider-request-details"), { target: { value: "Also the hinds." } });
  api.post.mockResolvedValue({ data: request({ details: "Also the hinds." }) });
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
  expect(api.post.mock.calls[2][1].operation_id).not.toBe(api.post.mock.calls[0][1].operation_id);
});

test("a retry answered with the earlier request, withdrawn since from the list, says so; sending again makes a new one", async () => {
  show();
  await openMenu();
  fireEvent.click(screen.getByTestId("owner-provider-service-ask-psv_1"));
  // The send lands but its answer is lost: the list, reloaded, shows it waiting.
  mine = [request({ details: null })];
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  // The owner withdraws it there.
  const withdrawn = request({ details: null, status: "withdrawn", revision: 2 });
  api.post.mockResolvedValueOnce({ data: withdrawn });
  fireEvent.click(await screen.findByTestId("owner-provider-request-withdraw-psr_1"));
  mine = [withdrawn];
  await waitFor(() => expect(screen.queryByTestId("owner-provider-request-withdraw-psr_1")).toBeNull());
  // Sending the unchanged form again carries the same id, and the server answers with the withdrawn request.
  api.post.mockResolvedValueOnce({ data: withdrawn });
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  await waitFor(() => expect(screen.getByTestId("owner-provider-request-notice")).toHaveTextContent(
    "That request was already sent, and it is no longer open. Send it again to make a new request."));
  expect(toast.success).not.toHaveBeenCalledWith("Request sent. It doesn't book a visit or charge anything.");
  const first = api.post.mock.calls[0][1].operation_id;
  expect(api.post.mock.calls[2][1].operation_id).toBe(first);
  // Sending again makes a new request.
  const fresh = request({ id: "psr_9", details: null });
  api.post.mockResolvedValueOnce({ data: fresh });
  mine = [withdrawn, fresh];
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Request sent. It doesn't book a visit or charge anything."));
  expect(api.post.mock.calls[3][1].operation_id).not.toBe(first);
  expect(await screen.findByTestId("owner-provider-request-psr_9")).toBeInTheDocument();
});

test("a retry answered with the earlier request, accepted since, points to it and doesn't invite a second", async () => {
  show();
  await openMenu();
  fireEvent.click(screen.getByTestId("owner-provider-service-ask-psv_1"));
  mine = [request({ details: null })];
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  await screen.findByTestId("owner-provider-request-psr_1");
  // The provider accepts it meanwhile; the retry carries the same id and the server answers with the accepted request.
  const accepted = request({ details: null, status: "accepted", decision: { note: null }, revision: 2 });
  mine = [accepted];
  api.post.mockResolvedValueOnce({ data: accepted });
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  await waitFor(() => expect(screen.getByTestId("owner-provider-request-notice")).toHaveTextContent(
    "That request was already sent, and it is now accepted. See it below."));
  expect(screen.getByTestId("owner-provider-request-notice")).not.toHaveTextContent("Send it again");
  // The form closed: nothing on screen sends the accepted work a second time.
  expect(screen.queryByTestId("owner-provider-request-send")).toBeNull();
  expect(screen.getByTestId("owner-provider-service-ask-psv_1")).toBeInTheDocument();
  expect(api.post.mock.calls[1][1].operation_id).toBe(api.post.mock.calls[0][1].operation_id);
  await waitFor(() => expect(screen.getByTestId("owner-provider-request-psr_1")).toHaveTextContent("Accepted"));
  expect(toast.success).not.toHaveBeenCalled();
});

test("a send answered 404 because the menus were switched off meanwhile hides the section", async () => {
  const { container } = show();
  await openMenu();
  fireEvent.click(screen.getByTestId("owner-provider-service-ask-psv_1"));
  mine = refused(404, "Not found");   // switched off: every route answers 404
  api.post.mockRejectedValueOnce(refused(404, "Not found"));
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  await waitFor(() => expect(container).toBeEmptyDOMElement());
});

test("a service gone from the menu reads in the server's words and the menu reloads", async () => {
  show();
  await openMenu();
  fireEvent.click(screen.getByTestId("owner-provider-service-ask-psv_1"));
  api.post.mockRejectedValueOnce(refused(404, "That service is not on this provider's menu."));
  menuAnswer = publicMenu([]);
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  expect(await screen.findByTestId("owner-provider-menu-empty")).toBeInTheDocument();
  expect(api.get.mock.calls.filter(([url]) => url === MENU)).toHaveLength(2);
  expect(screen.getByTestId("owner-provider-request-notice")).toHaveTextContent("That service is not on this provider's menu.");
});

test("lists this horse's requests in words; only a waiting one can be withdrawn, once for a double click", async () => {
  mine = [
    request(),
    request({ id: "psr_2", service_id: null, service: null, custom_title: "Pre-purchase help", status: "declined",
      decision: { by: "p1", at: "2026-12-06T09:00:00+00:00", note: "Booked out until January." }, revision: 2 }),
    request({ id: "psr_3", status: "accepted", decision: { by: "p1", at: "2026-12-06T09:00:00+00:00", note: null }, revision: 2 }),
    request({ id: "psr_9", horse_id: "other-horse", horse_name: "Comet" }),
  ];
  show();
  const waiting = await screen.findByTestId("owner-provider-request-psr_1");
  expect(waiting).toHaveTextContent("Waiting for the provider");
  expect(waiting).toHaveTextContent("Dr Avery Vet · Sent date:2026-12-05T09:00:00+00:00 · $85 fixed price · terms version 2");
  const declined = screen.getByTestId("owner-provider-request-psr_2");
  expect(declined).toHaveTextContent("Pre-purchase help (custom request)");
  expect(declined).toHaveTextContent("Declined");
  expect(declined).toHaveTextContent("Provider's note: Booked out until January.");
  expect(within(declined).queryByRole("button", { name: "Withdraw" })).toBeNull();
  expect(screen.getByTestId("owner-provider-request-psr_3")).toHaveTextContent("Accepted");
  expect(screen.queryByTestId("owner-provider-request-psr_9")).toBeNull();
  api.post.mockResolvedValue({ data: request({ status: "withdrawn", revision: 2 }) });
  const withdraw = screen.getByTestId("owner-provider-request-withdraw-psr_1");
  mine = [request({ status: "withdrawn", revision: 2 })];
  act(() => { fireEvent.click(withdraw); expect(withdraw).toBeEnabled(); fireEvent.click(withdraw); });
  await waitFor(() => expect(screen.getByTestId("owner-provider-request-psr_1")).toHaveTextContent("No longer open"));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(`${MINE}/psr_1/withdraw`, {}, mockConfig);
});

test("a withdrawal refused says so in the server's words and shows what is true now", async () => {
  mine = [request()];
  show();
  api.post.mockRejectedValueOnce(refused(409, "Only your own waiting request can be withdrawn."));
  mine = [request({ status: "accepted", decision: { by: "p1", at: "2026-12-06T09:00:00+00:00", note: null }, revision: 2 })];
  fireEvent.click(await screen.findByTestId("owner-provider-request-withdraw-psr_1"));
  expect(await screen.findByTestId("owner-provider-request-row-notice")).toHaveTextContent("Only your own waiting request can be withdrawn.");
  await waitFor(() => expect(screen.getByTestId("owner-provider-request-psr_1")).toHaveTextContent("Accepted"));
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("an unclear withdrawal is never sent again on its own: the list reloads and the person is asked to check", async () => {
  mine = [request()];
  render(<OwnerProviderServices horseId={HORSE} providers={[]} />);
  api.post.mockRejectedValueOnce(refused(500));
  fireEvent.click(await screen.findByTestId("owner-provider-request-withdraw-psr_1"));
  expect(await screen.findByTestId("owner-provider-request-row-notice")).toHaveTextContent("We couldn't confirm the withdrawal. Check this request's status before trying again.");
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.get.mock.calls.filter(([url]) => url === MINE)).toHaveLength(2);
  expect(screen.queryByTestId("owner-provider-services-open-p1")).toBeNull();   // no provider here to ask
});

test("a send answered after the person changed is not applied", async () => {
  show();
  await openMenu();
  fireEvent.click(screen.getByTestId("owner-provider-service-ask-psv_1"));
  let answer;
  api.post.mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
  fireEvent.click(screen.getByTestId("owner-provider-request-send"));
  const reads = api.get.mock.calls.length;
  mockCurrent = false;
  await act(async () => { answer({ data: request() }); await settle(); });
  expect(toast.success).not.toHaveBeenCalled();
  expect(api.get.mock.calls.length).toBe(reads);
});

// FF-46-R002 (G-068): the owner side may also ask a provider who holds a current grant on the horse, with a visit or
// not; the eligibility read lists them (request_eligibility's `providers`), with whether that grant shows them who
// owns the horse (`shows_name`). Where it doesn't, or the provider is there only through a visit, the owner is told
// the request won't show their name.
const NAME_HIDDEN = "This provider can't see who owns this horse, so your request won't show your name.";
const everyMenu = () => {
  const base = api.get.getMockImplementation();
  api.get.mockImplementation((url, config) => (url.startsWith("/provider-menus/")
    ? Promise.resolve({ data: { ...publicMenu(), provider: { id: decodeURIComponent(url.split("/").pop()), name: null } } })
    : base(url, config)));
};

test("a provider with a grant on the horse and no visit is offered, by the name the eligibility read gives", async () => {
  eligibility[HORSE] = { horse_id: HORSE, may_request: true, providers: [{ id: "p3", name: "Casey Farrier", shows_name: true }] };
  everyMenu();
  render(<OwnerProviderServices horseId={HORSE} providers={[]} />);
  const button = await screen.findByTestId("owner-provider-services-open-p3");
  expect(button).toHaveTextContent("Services from Casey Farrier");
  fireEvent.click(button);
  expect(await screen.findByTestId("owner-provider-menu")).toHaveTextContent("Sold and provided by Casey Farrier");
  expect(api.get).toHaveBeenCalledWith("/provider-menus/p3", mockConfig);
});

test("a provider on a visit and with a grant is offered once", async () => {
  eligibility[HORSE] = { horse_id: HORSE, may_request: true, providers: [{ id: "p1", name: "Avery Vet", shows_name: true }] };
  show();
  await screen.findByTestId("owner-provider-services-open-p1");
  expect(screen.getAllByTestId("owner-provider-services-open-p1")).toHaveLength(1);
  expect(screen.getByTestId("owner-provider-services-ask").parentElement).toHaveTextContent("Services from Dr Avery");
});

test("the owner is told the request won't show their name, unless the provider's grant shows who owns the horse",
  async () => {
  eligibility[HORSE] = { horse_id: HORSE, may_request: true, providers: [
    { id: "p1", name: "Dr Avery", shows_name: true }, { id: "p3", name: "Casey Farrier", shows_name: false }] };
  everyMenu();
  show();
  for (const [id, hidden] of [["p1", false], ["p2", true], ["p3", true]]) {   // p2: only on a visit
    fireEvent.click(await screen.findByTestId(`owner-provider-services-open-${id}`));
    fireEvent.click(await screen.findByTestId("owner-provider-service-ask-psv_1"));
    const form = await screen.findByTestId("owner-provider-request-form");
    if (hidden) expect(within(form).getByTestId("owner-provider-request-name-hidden")).toHaveTextContent(NAME_HIDDEN);
    else expect(within(form).queryByTestId("owner-provider-request-name-hidden")).toBeNull();
    fireEvent.click(screen.getByTestId(`owner-provider-services-open-${id}`));   // close it
    await waitFor(() => expect(screen.queryByTestId("owner-provider-menu")).toBeNull());
  }
});

test("an eligibility answer with no providers list, or a malformed one, offers the visit providers only", async () => {
  for (const providers of [undefined, null, "p3", [null, 7, { name: "No id" }]]) {
    eligibility[HORSE] = { horse_id: HORSE, may_request: true, providers };
    const { unmount } = show();
    await screen.findByTestId("owner-provider-services-open-p1");
    expect(screen.getAllByTestId(/^owner-provider-services-open-/).map((b) => b.dataset.testid))
      .toEqual(["owner-provider-services-open-p1", "owner-provider-services-open-p2"]);
    // Only a list says who would see the name: without one (an older server, which names everyone) nothing is promised.
    fireEvent.click(screen.getByTestId("owner-provider-services-open-p1"));
    fireEvent.click(await screen.findByTestId("owner-provider-service-ask-psv_1"));
    const form = await screen.findByTestId("owner-provider-request-form");
    if (Array.isArray(providers)) expect(within(form).getByTestId("owner-provider-request-name-hidden")).toBeInTheDocument();
    else expect(within(form).queryByTestId("owner-provider-request-name-hidden")).toBeNull();
    unmount();
  }
});
