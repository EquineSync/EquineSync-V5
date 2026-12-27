import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
let mockActor = { id: "owner", role: "horse_owner", barn_id: "barn" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => mockActor.barn_id } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ status: "account", ready: true, update: jest.fn(), preserve: jest.fn().mockResolvedValue(true),
  complete: jest.fn().mockResolvedValue(true), guardLeave: (leave) => leave() }) }));
jest.mock("../components/LeaseeGrantsPanel", () => () => null);
jest.mock("../components/HorseLedgerAccessPanel", () => () => null);
jest.mock("../components/HorseDocumentsSection", () => () => null);
jest.mock("../components/EmergencyVetAuthorizationCard", () => () => null);
jest.mock("../components/HealthReviewGrantToggle", () => () => null);
jest.mock("../components/StallRestPanel", () => () => null);
jest.mock("../components/CarePlanChangesPanel", () => () => null);
jest.mock("../components/ProviderDocumentsList", () => () => null);
import OwnerCareLedger, { OwnerChangeRequests } from "./OwnerCareLedger";
import CareOwnerRequestDetails from "../components/CareOwnerRequestDetails";
import { api } from "../lib/api";

// Shapes as backend/core/care_owner_requests.py returns them (_project + temporary_state; tests/test_care_owner_request*.py).
const LIST = "/horses/horse/care-requests";
const ENDED_NOTE = "The requested dates have passed. Nothing went back to the earlier care and nothing was marked done on its own; the barn reviews what happens next.";
const request = (over = {}) => ({ id: "cor_1", horse_id: "horse", category: "care_change", details: "Half ration while on box rest", duration: "ongoing",
  temporary: null, service: null, visibility: null, price: null, attachments: [], status: "submitted", requested_by: { user_id: "owner", name: "Olive Owner" },
  created_at: "2026-11-01T10:00:00+00:00", closed: null, status_history: [{ status: "submitted", at: "2026-11-01T10:00:00+00:00", by: "owner" }],
  temporary_state: null, ...over });
const summary = () => ({ horse_id: "horse", care_status: "all_clear", summary_cards: [], training_summary: {},
  visible_sections: { identity: { name: "Synthetic Juniper" } },
  recent_owner_requests: [{ id: "old-1", message: "Old ask-the-barn question", status: "new", created_at: "2026-10-19T00:00:00Z" }] });
const failure = (status, detail = "Server error") => Object.assign(new Error(String(status)), { response: { status, data: { detail } } });
// The services read as routes/care_owner_requests.py answers it: the barn's one-off services, and who the reader asks as
// (the same check as making a request). Request a change shows only while it answers.
const SERVICES = "/horses/horse/care-requests/services";
const CLIP = { catalog_item_id: "svc-clip", description: "Body clip", listed_amount: 85.0 };
const asks = (asking_as = "owner") => () => ({ data: { items: [CLIP], asking_as } });
const on = (items = [request()], asking_as = "owner") => ({ [LIST]: () => ({ data: { items } }), [SERVICES]: asks(asking_as) });
const servicesRead = () => api.get.mock.calls.filter(([path]) => path === SERVICES);
let routes;
const serve = (extra = {}) => {
  routes = { "/horse-ledger/horse/owner-summary": () => ({ data: summary() }), ...extra };
  api.get.mockImplementation(async (path) => {
    if (routes[path]) return routes[path]();
    throw failure(404, "Not Found");   // every other read, as with the switch off
  });
};
const page = () => <MemoryRouter initialEntries={["/my-horses/requests/horse"]}><Routes>
  <Route path="/my-horses/requests/:horseId" element={<OwnerCareLedger purpose="requests" />} /></Routes></MemoryRouter>;
const listRead = () => api.get.mock.calls.filter(([path]) => path === LIST);
async function settled() {
  await screen.findByText("Old ask-the-barn question");
  await waitFor(() => expect(listRead().length).toBeGreaterThan(0));
  await act(async () => {});
}
const typeOptions = () => within(screen.getByTestId("owner-request-drawer-type")).getAllByRole("option").map((o) => o.getAttribute("value"));

beforeEach(() => { jest.clearAllMocks(); mockActor = { id: "owner", role: "horse_owner", barn_id: "barn" }; });

test("off (the list answers 404): today's form with all four types and today's list, and nothing new", async () => {
  serve();
  render(page()); await settled();
  expect(listRead()[0][1]).toEqual(expect.objectContaining({ _expectedUser: "owner", _expectedBarn: "barn" }));
  expect(screen.queryByText("Request a change")).not.toBeInTheDocument();
  expect(screen.queryByTestId("owner-change-requests")).not.toBeInTheDocument();
  expect(screen.queryByTestId("owner-change-requests-failed")).not.toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(within(screen.getByTestId("owner-recent-requests")).getByRole("heading")).toHaveTextContent("Recent Requests");
  expect(screen.getByText("Showing up to 10 recent care requests for this horse.")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("owner-request-ask-button"));
  await screen.findByTestId("owner-request-drawer");
  expect(typeOptions()).toEqual(["question", "care_follow_up", "appointment_request", "other"]);
  expect(screen.queryByTestId("owner-request-drawer-change-note")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("on (the list answers 200): Request a change shows, the two overlapping old types go, and old requests stay listed", async () => {
  serve(on([request()]));
  render(page()); await settled();
  expect(await screen.findByRole("heading", { name: "Request a change" })).toBeInTheDocument();
  expect(screen.getByTestId("owner-change-request-open")).toHaveTextContent("Request a change");
  expect(within(screen.getByTestId("owner-change-request-list")).getByText("Half ration while on box rest")).toBeInTheDocument();
  // Two labelled lists: the old one still lists what was sent with Ask the barn.
  expect(screen.getByText("Old ask-the-barn question")).toBeInTheDocument();
  expect(await within(screen.getByTestId("owner-recent-requests")).findByRole("heading", { name: "Barn Requests" })).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Change Requests" })).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("owner-request-ask-button"));
  await screen.findByTestId("owner-request-drawer");
  expect(typeOptions()).toEqual(["question", "other"]);
  expect(screen.getByTestId("owner-request-drawer-change-note")).toHaveTextContent("use Request a change on this page");
});

test("a 500 on the list read is not treated as off: it says the read failed and offers nothing new until it answers", async () => {
  let answer = () => Promise.reject(failure(500));
  serve({ [LIST]: () => answer(), [SERVICES]: asks() });
  render(page()); await settled();
  expect(await screen.findByRole("alert")).toHaveTextContent("could not be loaded");
  expect(screen.queryByTestId("owner-change-request-open")).not.toBeInTheDocument();
  expect(screen.queryByText(/not available|turned off|switched off/i)).not.toBeInTheDocument();
  answer = async () => ({ data: { items: [] } });
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByTestId("owner-change-request-open")).toBeInTheDocument();
  expect(screen.getByText("No change requests were returned for this horse.")).toBeInTheDocument();
});

test("a failed list read hides Request a change, so Ask the barn keeps all four types even though the services read answered", async () => {
  serve({ [LIST]: () => Promise.reject(failure(500)), [SERVICES]: asks() });
  render(page()); await settled();
  await waitFor(() => expect(servicesRead().length).toBeGreaterThan(0));
  await act(async () => {});
  expect(await screen.findByTestId("owner-change-requests-failed")).toBeInTheDocument();
  // An owner can ask for a visibility change, so their failed list names those too.
  expect(within(screen.getByTestId("owner-change-requests-failed")).getByRole("alert")).toHaveTextContent(
    "Care change, service and visibility requests could not be loaded for this horse.");
  expect(screen.queryByTestId("owner-change-requests")).not.toBeInTheDocument();
  expect(within(screen.getByTestId("owner-recent-requests")).getByRole("heading", { name: "Recent Requests" })).toBeInTheDocument();
  await openDrawer();
  expect(typeOptions()).toEqual(["question", "care_follow_up", "appointment_request", "other"]);
  expect(screen.queryByTestId("owner-request-drawer-change-note")).not.toBeInTheDocument();
});

test("a failed list names what it holds only once the services read says whose it is", async () => {
  const failed = async () => within(await screen.findByTestId("owner-change-requests-failed")).getByRole("alert");
  // An owner-role lessee (the owner loader admits them): their list holds only their own requests, never visibility.
  mockActor = { id: "lessee-1", role: "horse_owner", barn_id: "barn" };
  serve({ [LIST]: () => Promise.reject(failure(500)), [SERVICES]: asks("lessee") });
  const lessee = render(page()); await settled();
  await waitFor(() => expect(servicesRead().length).toBeGreaterThan(0));
  await act(async () => {});
  expect(await failed()).toHaveTextContent("Your care change and service requests could not be loaded for this horse.");
  lessee.unmount();
  // Neither read answers: the words name no kind of request.
  serve({ [LIST]: () => Promise.reject(failure(500)), [SERVICES]: () => Promise.reject(failure(500)) });
  render(page()); await settled();
  await act(async () => {});
  expect(await failed()).toHaveTextContent("Change requests could not be loaded for this horse. Try again in a moment.");
  expect(await failed()).not.toHaveTextContent(/visibility|Your/);
});

test("a minor lessee, refused by the services read, gets words that name no kind of request", async () => {
  // care_owner_requests._owner_side finds a lessee's standing first, then refuses a minor; list_for still answers them.
  mockActor = { id: "lessee-1", role: "horse_owner", barn_id: "barn" };
  const refused = () => Promise.reject(failure(403, "A minor's request is made by their guardian"));
  serve({ [LIST]: () => Promise.reject(failure(500)), [SERVICES]: refused });
  const view = render(page()); await settled();
  await waitFor(() => expect(servicesRead().length).toBeGreaterThan(0));
  await act(async () => {});
  const failed = within(await screen.findByTestId("owner-change-requests-failed")).getByRole("alert");
  expect(failed).toHaveTextContent("Change requests could not be loaded for this horse. Try again in a moment.");
  expect(failed).not.toHaveTextContent(/visibility|Your/);
  view.unmount();
  // A lessee's list holds only their own requests (list_for filters on requested_by.user_id).
  const own = request({ id: "cor_mine", requested_as: "lessee", requested_by: { user_id: "lessee-1", name: "Lee Lessee" },
    status_history: [{ status: "submitted", at: "2026-11-01T10:00:00+00:00", by: "lessee-1" }] });
  serve({ [LIST]: () => ({ data: { items: [own] } }), [SERVICES]: refused });
  render(page()); await settled();
  await waitFor(() => expect(servicesRead().length).toBeGreaterThan(0));
  await act(async () => {});
  expect(await screen.findByTestId("owner-change-request-list-note")).toHaveTextContent("Requests asked for with Request a change.");
  expect(screen.getByTestId("owner-change-request-list-note")).not.toHaveTextContent(/visibility/);
  // Withdrawing runs the same check (_close calls _owner_side), so a refused reader isn't offered it.
  expect(within(screen.getByTestId("owner-change-request-cor_mine")).queryByRole("button", { name: "Withdraw request" })).not.toBeInTheDocument();
});

test("a refusal is kept when a later services read fails: it still says nothing about checking", async () => {
  mockActor = { id: "manager", role: "barn_manager", barn_id: "barn" };
  let services = () => Promise.reject(failure(403, "Only the horse's owner or guardian can make this request"));
  serve({ [LIST]: () => ({ data: { items: [request()] } }), [SERVICES]: () => services() });
  const view = render(<OwnerChangeRequests horseId="horse" refreshVersion={0} />);
  expect(await screen.findByText("Half ration while on box rest")).toBeInTheDocument();
  await waitFor(() => expect(servicesRead()).toHaveLength(1));
  services = () => Promise.reject(failure(500));
  view.rerender(<OwnerChangeRequests horseId="horse" refreshVersion={1} />);
  await waitFor(() => expect(servicesRead()).toHaveLength(2));
  await act(async () => {});
  expect(screen.queryByTestId("owner-change-requests-asking-failed")).not.toBeInTheDocument();
  expect(screen.queryByTestId("owner-change-requests")).not.toBeInTheDocument();
});

test("with the services read failing, the list note names no kind of request", async () => {
  serve({ [LIST]: () => ({ data: { items: [request()] } }), [SERVICES]: () => Promise.reject(failure(500)) });
  render(page()); await settled();
  expect(await screen.findByTestId("owner-change-request-list-note")).toHaveTextContent("Requests asked for with Request a change.");
  // A failed services read says nothing about withdrawing: the reader's own request still offers it.
  expect(within(screen.getByTestId("owner-change-request-cor_1")).getByRole("button", { name: "Withdraw request" })).toBeInTheDocument();
});

test("a withdrawal confirmation opened before the services read refuses closes when it does", async () => {
  // A minor owner's own request from before they were known as a minor: the list shows it, the services read refuses.
  let answer;
  serve({ [LIST]: () => ({ data: { items: [request()] } }), [SERVICES]: () => new Promise((resolve, reject) => { answer = reject; }) });
  render(page()); await settled();
  const mine = await screen.findByTestId("owner-change-request-cor_1");
  fireEvent.click(within(mine).getByRole("button", { name: "Withdraw request" }));
  expect(within(mine).getByRole("button", { name: "Yes, withdraw it" })).toBeInTheDocument();
  await act(async () => answer(failure(403, "A minor's request is made by their guardian")));
  expect(within(mine).queryByRole("button", { name: "Yes, withdraw it" })).not.toBeInTheDocument();
  expect(within(mine).queryByRole("button", { name: "Withdraw request" })).not.toBeInTheDocument();
  // A later read that allows withdrawing (once they are no longer a minor) offers Withdraw again; the earlier
  // question doesn't come back on its own.
  routes[SERVICES] = asks("owner");
  fireEvent.click(screen.getByRole("button", { name: "Refresh requests" }));
  const again = screen.getByTestId("owner-change-request-cor_1");
  expect(await within(again).findByRole("button", { name: "Withdraw request" })).toBeInTheDocument();
  expect(within(again).queryByRole("button", { name: "Yes, withdraw it" })).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("a 200 that isn't a list of this horse's requests is a failed read, never on", async () => {
  serve(on([request({ horse_id: "another-horse" })]));
  render(page()); await settled();
  expect(await screen.findByTestId("owner-change-requests-failed")).toBeInTheDocument();
  expect(screen.queryByText("Half ration while on box rest")).not.toBeInTheDocument();
});

test("the person who asked withdraws a submitted request; a lessee's request relayed to the owner offers no withdraw", async () => {
  const relayed = request({ id: "cor_lessee", requested_as: "lessee", requested_by: { user_id: "lessee-1", name: "Lee Lessee" }, details: "Lessee ask" });
  serve(on([request(), relayed]));
  render(page()); await settled();
  const mine = await screen.findByTestId("owner-change-request-cor_1");
  expect(within(screen.getByTestId("owner-change-request-cor_lessee")).queryByRole("button", { name: "Withdraw request" })).not.toBeInTheDocument();
  expect(within(screen.getByTestId("owner-change-request-cor_lessee")).getByText(/by Lee Lessee, as the horse's lessee/)).toBeInTheDocument();
  // Only the person who asked reads a request's messages (the server answers anyone else 404).
  expect(within(screen.getByTestId("owner-change-request-cor_lessee")).queryByRole("button", { name: "Messages about this request" })).not.toBeInTheDocument();
  expect(within(mine).getByRole("button", { name: "Messages about this request" })).toBeInTheDocument();
  fireEvent.click(within(mine).getByRole("button", { name: "Withdraw request" }));
  expect(within(mine).getByText(/closes this request for good/)).toBeInTheDocument();
  api.post.mockResolvedValueOnce({ data: { replayed: false, request: request({ status: "withdrawn",
    closed: { status: "withdrawn", at: "2026-11-02T10:00:00+00:00", by: { user_id: "owner", name: "Olive Owner" }, reason: null } }) } });
  fireEvent.click(within(mine).getByRole("button", { name: "Yes, withdraw it" }));
  await waitFor(() => expect(screen.getByTestId("care-request-status-cor_1")).toHaveTextContent("Withdrawn"));
  expect(api.post).toHaveBeenCalledWith("/horses/horse/care-requests/cor_1/withdraw", null, expect.objectContaining({ _expectedUser: "owner", _expectedBarn: "barn" }));
  expect(within(mine).queryByRole("button", { name: "Withdraw request" })).not.toBeInTheDocument();
});

test("a refused withdrawal shows the server's own words", async () => {
  serve(on([request()]));
  render(page()); await settled();
  const mine = await screen.findByTestId("owner-change-request-cor_1");
  fireEvent.click(within(mine).getByRole("button", { name: "Withdraw request" }));
  api.post.mockRejectedValueOnce(failure(409, { code: "care_request_closed", message: "This request is already cancelled; nothing changed." }));
  fireEvent.click(within(mine).getByRole("button", { name: "Yes, withdraw it" }));
  expect(await within(mine).findByRole("alert")).toHaveTextContent("This request is already cancelled; nothing changed.");
});

async function openForm(services = { data: { items: [CLIP], asking_as: "owner" } }) {
  routes[SERVICES] = () => services;
  fireEvent.click(await screen.findByTestId("owner-change-request-open"));
  return screen.findByRole("textbox", { name: "Details" });
}

test("an unclear save is checked through the receipt route before any resend, and a resend keeps its request_id", async () => {
  serve(on([]));
  render(page()); await settled();
  fireEvent.change(await openForm(), { target: { value: "Extra hay at night" } });
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  fireEvent.click(screen.getByRole("button", { name: "Send request" }));
  expect(await screen.findByTestId("owner-change-request-error")).toHaveTextContent("Check it before sending it again");
  const [path, sent] = api.post.mock.calls[0];
  expect(path).toBe(LIST);
  expect(sent).toEqual({ category: "care_change", details: "Extra hay at night", duration: "ongoing", request_id: expect.any(String) });
  expect(screen.queryByRole("button", { name: "Send request" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Send it again" })).not.toBeInTheDocument();
  const receipt = `/horses/horse/care-requests/receipts/${encodeURIComponent(sent.request_id)}`;
  routes[receipt] = () => ({ data: { state: "unknown", request: null } });
  fireEvent.click(screen.getByRole("button", { name: "Check this request" }));
  expect(await screen.findByText(/no record of this request yet/)).toBeInTheDocument();
  expect(api.get.mock.calls.some(([p]) => p === receipt)).toBe(true);
  expect(api.post).toHaveBeenCalledTimes(1);   // never sent again on its own
  api.post.mockResolvedValueOnce({ data: { replayed: true, request: request({ id: "cor_new", details: "Extra hay at night" }) } });
  fireEvent.click(screen.getByRole("button", { name: "Send it again" }));
  expect(await screen.findByText("Your request reached the barn. Nothing changes until the barn answers.")).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(2);
  expect(api.post.mock.calls[1][1]).toEqual(sent);   // the same request and request_id: a replay, never a second request
  expect(within(screen.getByTestId("owner-change-request-list")).getByText("Extra hay at night")).toBeInTheDocument();
});

test("a receipt that says recorded finishes the request with no second send", async () => {
  serve(on([]));
  render(page()); await settled();
  fireEvent.change(await openForm(), { target: { value: "Fly mask on in the day" } });
  api.post.mockRejectedValueOnce(failure(502));
  fireEvent.click(screen.getByRole("button", { name: "Send request" }));
  await screen.findByRole("button", { name: "Check this request" });
  const { request_id: id } = api.post.mock.calls[0][1];
  routes[`/horses/horse/care-requests/receipts/${id}`] = () => ({ data: { state: "recorded", request: request({ id: "cor_rec", details: "Fly mask on in the day" }) } });
  fireEvent.click(screen.getByRole("button", { name: "Check this request" }));
  expect(await screen.findByText("Your request reached the barn. Nothing changes until the barn answers.")).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a refused send shows the server's words and records nothing to check", async () => {
  serve(on([]));
  render(page()); await settled();
  fireEvent.change(await openForm(), { target: { value: "Change who sees vet records" } });
  fireEvent.click(screen.getByRole("radio", { name: "A change to who sees this horse's information" }));
  fireEvent.change(screen.getByRole("textbox", { name: /What should be shared/ }), { target: { value: "Vet records" } });
  fireEvent.change(screen.getByRole("textbox", { name: "With whom" }), { target: { value: "Farrier" } });
  // Reachable: the horse changed hands between the services read and the send.
  api.post.mockRejectedValueOnce(failure(403, "Only the horse's owner, guardian, or a lessee whose lease grants care requests can make this request"));
  fireEvent.click(screen.getByRole("button", { name: "Send request" }));
  expect(await screen.findByTestId("owner-change-request-error")).toHaveTextContent(
    "Only the horse's owner, guardian, or a lessee whose lease grants care requests can make this request");
  expect(api.post.mock.calls[0][1]).toEqual(expect.objectContaining({ category: "visibility", visibility: { what: "Vet records", with_whom: "Farrier" } }));
  expect(screen.getByRole("button", { name: "Send request" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Check this request" })).not.toBeInTheDocument();
});

test("a services read that refuses when the form opens is the server's words, and no form is offered", async () => {
  serve(on([]));
  render(page()); await settled();
  // Reachable: the horse changed hands after the services read showed Request a change.
  routes[SERVICES] = () => Promise.reject(failure(403, "Only the horse's owner or guardian can make this request"));
  fireEvent.click(await screen.findByTestId("owner-change-request-open"));
  expect(await screen.findByRole("alert")).toHaveTextContent("Only the horse's owner or guardian can make this request");
  expect(screen.queryByRole("button", { name: "Send request" })).not.toBeInTheDocument();
});

test("a temporary change shows its dates, the time zone it names, what was asked for afterward and its phase", async () => {
  const temporary = request({ duration: "temporary", temporary: { start_date: "2026-11-10", end_date: "2026-11-24", timezone: "America/New_York", afterward: "return_to_current" },
    temporary_state: { phase: "ended", today: "2026-11-25", afterward: "return_to_current", review_required: true, end_review: null, note: ENDED_NOTE } });
  const upcoming = request({ id: "cor_up", duration: "temporary", temporary: { start_date: "2027-01-05", end_date: "2027-01-09", timezone: "Europe/London", afterward: "review" },
    temporary_state: { phase: "upcoming", today: "2026-12-09", afterward: "review", review_required: false, end_review: null } });
  serve(on([temporary, upcoming]));
  render(page()); await settled();
  await screen.findByTestId("care-request-dates-cor_1");
  expect(screen.getByTestId("care-request-dates-cor_1")).toHaveTextContent("Nov 10, 2026 to Nov 24, 2026, in the time zone America/New_York");
  const ended = screen.getByTestId("care-request-details-cor_1");
  expect(within(ended).getByText("Asked for afterward: Back to the current care")).toBeInTheDocument();
  expect(screen.getByTestId("care-request-phase-cor_1")).toHaveTextContent("Ended");
  expect(screen.getByTestId("care-request-review-required-cor_1")).toHaveTextContent("Review required");
  expect(within(ended).getByText(ENDED_NOTE)).toBeInTheDocument();
  expect(screen.getByTestId("care-request-dates-cor_up")).toHaveTextContent("Europe/London");
  expect(screen.getByTestId("care-request-phase-cor_up")).toHaveTextContent("Upcoming");
  expect(within(screen.getByTestId("care-request-details-cor_up")).getByText("Asked for afterward: The barn reviews what happens next")).toBeInTheDocument();
  expect(screen.queryByTestId("care-request-review-required-cor_up")).not.toBeInTheDocument();
});

test("the end review shows to the requester as the server returns it", async () => {
  const reviewed = request({ duration: "temporary", temporary: { start_date: "2026-11-10", end_date: "2026-11-24", timezone: "UTC", afterward: "review" },
    temporary_state: { phase: "ended", today: "2026-11-25", afterward: "review", review_required: false, note: ENDED_NOTE,
      end_review: { outcome: "care_plan_updated", note: "Back to full ration from today.", at: "2026-11-26T09:00:00+00:00", by: { user_id: "manager-1", name: "Mia Manager" } } } });
  serve(on([reviewed]));
  render(page()); await settled();
  const review = await screen.findByTestId("care-request-end-review-cor_1");
  expect(review).toHaveTextContent("The barn reviewed the end: the care plan was updated.");
  expect(review).toHaveTextContent("Note: Back to full ration from today.");
  expect(review).not.toHaveTextContent("Mia Manager");
});

test("a catalogue service shows at its listed price and a custom one as not quoted, in the list and the form", async () => {
  const offered = request({ category: "service", duration: null, service: { kind: "offered", catalog_item_id: "svc-clip", description: "Body clip" },
    price: { state: "listed", amount: 85.0, note: "The barn's listed price, not a quote or a charge." } });
  const custom = request({ id: "cor_custom", category: "service", duration: null, service: { kind: "custom", description: "Plait for Saturday" },
    price: { state: "not_quoted", note: "Not quoted. The barn replies with any price." } });
  serve(on([offered, custom]));
  render(page()); await settled();
  expect(await screen.findByTestId("care-request-price-cor_1")).toHaveTextContent("Listed price: $85.00. The barn's listed price, not a quote or a charge.");
  expect(screen.getByTestId("care-request-price-cor_custom")).toHaveTextContent("Not quoted.");
  expect(screen.getByTestId("care-request-price-cor_custom")).not.toHaveTextContent("$");
  fireEvent.change(await openForm(), { target: { value: "Before the show" } });
  fireEvent.click(screen.getByRole("radio", { name: "A service" }));
  expect(screen.getByRole("option", { name: "Body clip, listed price $85.00" })).toBeInTheDocument();
  fireEvent.change(screen.getByRole("combobox", { name: "Service" }), { target: { value: "svc-clip" } });
  api.post.mockResolvedValueOnce({ data: { replayed: false, request: offered } });
  fireEvent.click(screen.getByRole("button", { name: "Send request" }));
  await screen.findByText("Your request reached the barn. Nothing changes until the barn answers.");
  expect(api.post.mock.calls[0][1]).toEqual({ category: "service", details: "Before the show", service: { catalog_item_id: "svc-clip" }, request_id: expect.any(String) });
});

test("a temporary care change is sent with its start, end, time zone and afterward", async () => {
  serve(on([]));
  render(page()); await settled();
  fireEvent.change(await openForm(), { target: { value: "Box rest ration" } });
  fireEvent.click(screen.getByRole("radio", { name: "For set dates" }));
  fireEvent.change(screen.getByLabelText("Start date"), { target: { value: "2026-12-20" } });
  fireEvent.change(screen.getByLabelText("End date"), { target: { value: "2026-12-10" } });
  fireEvent.change(screen.getByRole("combobox", { name: "Time zone the dates are in" }), { target: { value: "America/Chicago" } });
  fireEvent.click(screen.getByRole("radio", { name: "The barn reviews what happens next" }));
  fireEvent.click(screen.getByRole("button", { name: "Send request" }));
  expect(await screen.findByTestId("owner-change-request-error")).toHaveTextContent("The end date must not be before the start date.");
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("End date"), { target: { value: "2026-12-30" } });
  api.post.mockResolvedValueOnce({ data: { replayed: false, request: request({ id: "cor_t" }) } });
  fireEvent.click(screen.getByRole("button", { name: "Send request" }));
  await screen.findByText("Your request reached the barn. Nothing changes until the barn answers.");
  expect(api.post.mock.calls[0][1]).toEqual({ category: "care_change", details: "Box rest ration", duration: "temporary",
    temporary: { start_date: "2026-12-20", end_date: "2026-12-30", timezone: "America/Chicago", afterward: "review" }, request_id: expect.any(String) });
});

test("the barn's messages are read, and the owner side is offered no way to start one", async () => {
  serve({ [LIST]: () => ({ data: { items: [request()] } }),
    "/horses/horse/care-requests/cor_1/messages": () => ({ data: { items: [
      { id: "m1", from_user_id: "manager-1", from_name: "Mia Manager", body: "Friday works for the plait.", created_at: "2026-11-02T10:00:00+00:00" }] } }) });
  render(page()); await settled();
  const row = await screen.findByTestId("owner-change-request-cor_1");
  fireEvent.click(within(row).getByRole("button", { name: "Messages about this request" }));
  expect(await within(row).findByText("Friday works for the plait.")).toBeInTheDocument();
  expect(within(row).getByText(/Mia Manager/)).toBeInTheDocument();
  expect(within(row).getByText(/Starting a message from the owner side is not available yet/)).toBeInTheDocument();
  expect(within(row).queryByRole("textbox")).not.toBeInTheDocument();
  expect(api.get.mock.calls.some(([p]) => p.endsWith("/messages/draft"))).toBe(false);
});

describe("an answer that arrives after the person, role or barn changed is not applied", () => {
  test.each(["actor", "barn", "role"])("late list and services reads after a %s change", async (kind) => {
    const finish = {};
    api.get.mockImplementation((path) => new Promise((resolve) => { finish[path] = finish[path] || resolve; }));
    const told = jest.fn();
    const view = render(<OwnerChangeRequests horseId="horse" onAvailability={told} />);
    await waitFor(() => expect(Object.keys(finish).sort()).toEqual([LIST, SERVICES]));
    mockActor = { ...mockActor, ...(kind === "actor" ? { id: "someone-else" } : kind === "barn" ? { barn_id: "other-barn" } : { role: "groom" }) };
    view.rerender(<OwnerChangeRequests horseId="horse" onAvailability={told} />);
    await act(async () => { finish[LIST]({ data: { items: [request()] } }); finish[SERVICES](asks()()); });
    expect(screen.queryByText("Half ration while on box rest")).not.toBeInTheDocument();
    expect(screen.queryByText("Request a change")).not.toBeInTheDocument();
    expect(told).not.toHaveBeenCalledWith(expect.objectContaining({ list: "on" }));
    expect(told).not.toHaveBeenCalledWith(expect.objectContaining({ asking: "owner" }));
  });

  test("a late withdrawal answer is not applied, and the lock clears what was shown", async () => {
    api.get.mockImplementation(async (path) => (path === SERVICES ? asks()() : { data: { items: [request()] } }));
    let finish;
    api.post.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
    const view = render(<OwnerChangeRequests horseId="horse" />);
    const row = await screen.findByTestId("owner-change-request-cor_1");
    fireEvent.click(within(row).getByRole("button", { name: "Withdraw request" }));
    fireEvent.click(within(row).getByRole("button", { name: "Yes, withdraw it" }));
    expect(within(row).getByRole("button", { name: "Withdrawing…" })).toBeDisabled();
    expect(api.post).toHaveBeenCalledTimes(1);
    mockActor = { ...mockActor, id: "someone-else" };
    view.rerender(<OwnerChangeRequests horseId="horse" />);
    expect(screen.queryByText("Half ration while on box rest")).not.toBeInTheDocument();
    await act(async () => finish({ data: { replayed: false, request: request({ status: "withdrawn" }) } }));
    expect(screen.queryByText("Withdrawn")).not.toBeInTheDocument();
    expect(screen.queryByTestId("owner-change-request-cor_1")).not.toBeInTheDocument();
  });
});

const fullPage = () => <MemoryRouter initialEntries={["/owner/horses/horse"]}><Routes>
  <Route path="/owner/horses/:horseId" element={<OwnerCareLedger />} /></Routes></MemoryRouter>;
async function openDrawer() {
  fireEvent.click(await screen.findByTestId("owner-request-ask-button"));
  await screen.findByTestId("owner-request-drawer");
}

async function fullSettled() {
  await screen.findByText("Old ask-the-barn question");
  await waitFor(() => expect(listRead().length).toBeGreaterThan(0));
  await waitFor(() => expect(servicesRead().length).toBeGreaterThan(0));
  await act(async () => {});
}
const VISIBILITY = "A change to who sees this horse's information";

// Lead ruling (B12 scope): one Request a change, on the Requests view and the full view, shown only while the services
// read answers (the same owner-side check as sending). No role lists: the server's answer decides.
describe("the full view (/owner/horses/:id): the same Request a change, behind the same services read", () => {
  test("the owner: Request a change shows here too, and Ask the barn drops the two types it asks for", async () => {
    serve(on());
    render(fullPage()); await fullSettled();
    expect(await screen.findByRole("heading", { name: "Request a change" })).toBeInTheDocument();
    expect(within(screen.getByTestId("owner-change-request-list")).getByText("Half ration while on box rest")).toBeInTheDocument();
    expect(screen.queryByTestId("owner-change-request-lessee")).not.toBeInTheDocument();
    expect(screen.getByTestId("owner-change-request-list-note")).toHaveTextContent(
      "Care changes, services and visibility changes asked for with Request a change.");
    // Beside Change Requests, "Barn Requests" needs the line that says what the list holds.
    expect(within(screen.getByTestId("owner-recent-requests")).getByRole("heading", { name: "Barn Requests" })).toBeInTheDocument();
    expect(within(screen.getByTestId("owner-recent-requests")).getByText("Showing up to 10 recent requests sent with Ask the barn for this horse.")).toBeInTheDocument();
    await openDrawer();
    expect(typeOptions()).toEqual(["question", "other"]);
    const note = screen.getByTestId("owner-request-drawer-change-note");
    expect(note).toHaveTextContent(/^To ask for a care change or a service, use Request a change on this page\.$/);
    expect(within(note).queryByRole("link")).not.toBeInTheDocument();
  });

  test("a refresh keeps the last answer while the services read runs, and a failed one keeps it", async () => {
    serve(on());
    render(fullPage()); await fullSettled();
    let answer;
    routes[SERVICES] = () => new Promise((resolve, reject) => { answer = { resolve, reject }; });
    fireEvent.click(screen.getByRole("button", { name: "Refresh care" }));
    await waitFor(() => expect(servicesRead()).toHaveLength(2));
    await openDrawer();
    expect(typeOptions()).toEqual(["question", "other"]);   // still narrowed while the re-read runs
    await act(async () => answer.reject(failure(500)));
    expect(typeOptions()).toEqual(["question", "other"]);   // and after it fails
    expect(screen.getByTestId("owner-change-request-open")).toBeInTheDocument();
    expect(screen.queryByTestId("owner-change-requests-asking-failed")).not.toBeInTheDocument();
    expect(screen.queryByTestId("owner-request-drawer-retired")).not.toBeInTheDocument();
  });

  test("a minor owner's verified guardian asks here as the owner side, visibility included", async () => {
    mockActor = { id: "guardian", role: "parent", barn_id: "barn" };
    serve(on([]));
    render(fullPage()); await fullSettled();
    expect(await screen.findByTestId("owner-change-request-open")).toBeInTheDocument();
    await openForm();
    expect(screen.getByRole("radio", { name: VISIBILITY })).toBeInTheDocument();
    expect(screen.queryByTestId("owner-change-request-lessee")).not.toBeInTheDocument();
    await openDrawer();
    expect(typeOptions()).toEqual(["question", "other"]);
  });

  test("a lessee whose lease grants care requests is told first that the owner is told too, and is offered no visibility change", async () => {
    mockActor = { id: "lessee-1", role: "horse_owner", barn_id: "barn" };   // the owner loader admits this role for an active lessee
    const own = request({ id: "cor_mine", requested_as: "lessee", requested_by: { user_id: "lessee-1", name: "Lee Lessee" }, details: "Extra turnout" });
    serve(on([own], "lessee"));
    render(fullPage()); await fullSettled();
    expect(await screen.findByTestId("owner-change-request-lessee")).toHaveTextContent(
      "You're asking as this horse's lessee. Your request is marked as a lessee's, and the horse's owner (or a minor owner's guardian) is told of it and of each change.");
    expect(within(screen.getByTestId("owner-change-requests")).getByText("Ask the barn for a change to this horse's care, or for a service.")).toBeInTheDocument();
    // A lessee's list holds only their own requests, and a lessee can't ask for a visibility change.
    expect(screen.getByTestId("owner-change-request-list-note")).toHaveTextContent("Care changes and services you asked for with Request a change.");
    // Their own request: unnamed, marked as a lessee's, and theirs to withdraw.
    const mine = screen.getByTestId("owner-change-request-cor_mine");
    expect(within(mine).getByText(/, as the horse's lessee/)).toBeInTheDocument();
    expect(within(mine).queryByText(/by Lee Lessee/)).not.toBeInTheDocument();
    expect(within(mine).getByRole("button", { name: "Withdraw request" })).toBeInTheDocument();
    // The server holds every message draft and send about a lessee's request, so there is no panel to open.
    expect(within(mine).queryByRole("button", { name: "Messages about this request" })).not.toBeInTheDocument();
    expect(within(mine).getByTestId("owner-change-request-messages-held")).toHaveTextContent(
      "Messages about a lessee's request are not available yet. The owner is told of the request and of each change.");
    fireEvent.change(await openForm({ data: { items: [CLIP], asking_as: "lessee" } }), { target: { value: "Extra hay at night" } });
    expect(screen.queryByRole("radio", { name: VISIBILITY })).not.toBeInTheDocument();
    expect(screen.getByRole("radio", { name: "A service" })).toBeInTheDocument();
    api.post.mockRejectedValueOnce(failure(409, { code: "care_request_owner_unreachable",
      message: "The horse's owner can't be told of this request yet, so it was not sent. Ask the barn directly." }));
    fireEvent.click(screen.getByRole("button", { name: "Send request" }));
    expect(await screen.findByTestId("owner-change-request-error")).toHaveTextContent(
      "The horse's owner can't be told of this request yet, so it was not sent. Ask the barn directly.");
    await openDrawer();
    expect(typeOptions()).toEqual(["question", "other"]);
  });

  test("a lessee whose lease doesn't grant care requests: the list answers 404 and the services read 403, so nothing new and four types", async () => {
    mockActor = { id: "lessee-1", role: "horse_owner", barn_id: "barn" };   // the owner loader admits this role for an active lessee
    serve({ [SERVICES]: () => Promise.reject(failure(403,
      "Only the horse's owner, guardian, or a lessee whose lease grants care requests can make this request")) });
    render(fullPage()); await fullSettled();
    expect(screen.queryByTestId("owner-change-requests")).not.toBeInTheDocument();
    expect(screen.queryByTestId("owner-change-request-list")).not.toBeInTheDocument();
    expect(screen.queryByTestId("owner-change-requests-asking-failed")).not.toBeInTheDocument();
    await openDrawer();
    expect(typeOptions()).toEqual(["question", "care_follow_up", "appointment_request", "other"]);
    expect(screen.queryByTestId("owner-request-drawer-change-note")).not.toBeInTheDocument();
  });

  test("staff: the list reads, the services read answers 403, so no Request a change and Ask the barn keeps four types", async () => {
    mockActor = { id: "manager", role: "barn_manager", barn_id: "barn" };
    serve({ [LIST]: () => ({ data: { items: [request()] } }),
      [SERVICES]: () => Promise.reject(failure(403, "Only the horse's owner or guardian can make this request")) });
    render(fullPage()); await fullSettled();
    expect(await within(screen.getByTestId("owner-change-request-list")).findByText("Half ration while on box rest")).toBeInTheDocument();
    expect(screen.queryByTestId("owner-change-requests")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Request a change" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Withdraw request" })).not.toBeInTheDocument();
    expect(screen.queryByTestId("owner-change-requests-asking-failed")).not.toBeInTheDocument();   // a 403 is an answer, not a failure
    await openDrawer();
    expect(typeOptions()).toEqual(["question", "care_follow_up", "appointment_request", "other"]);
  });

  test("off (both reads 404): today's form with all four types and no note", async () => {
    serve();
    render(fullPage()); await fullSettled();
    expect(screen.queryByTestId("owner-change-request-list")).not.toBeInTheDocument();
    expect(screen.queryByTestId("owner-change-requests")).not.toBeInTheDocument();
    expect(within(screen.getByTestId("owner-recent-requests")).getByRole("heading", { name: "Recent Requests" })).toBeInTheDocument();
    expect(within(screen.getByTestId("owner-recent-requests")).queryByText(/^Showing up to 10 recent/)).not.toBeInTheDocument();
    await openDrawer();
    expect(typeOptions()).toEqual(["question", "care_follow_up", "appointment_request", "other"]);
    expect(screen.queryByTestId("owner-request-drawer-change-note")).not.toBeInTheDocument();
  });
});

test("a care follow-up chosen before the services read says Request a change shows stays shown, but isn't sent from Ask the barn", async () => {
  let answer;
  serve({ [LIST]: () => ({ data: { items: [] } }), [SERVICES]: () => new Promise((resolve) => { answer = resolve; }) });
  render(page()); await settled();
  await openDrawer();
  fireEvent.change(screen.getByTestId("owner-request-drawer-type"), { target: { value: "care_follow_up" } });
  fireEvent.change(screen.getByTestId("owner-request-drawer-message"), { target: { value: "Check the left fore" } });
  expect(screen.getByTestId("owner-request-submit")).toBeEnabled();
  await act(async () => answer(asks()()));
  expect(screen.getByTestId("owner-request-drawer-type")).toHaveValue("care_follow_up");
  expect(screen.getByTestId("owner-request-drawer-retired")).toHaveTextContent(
    "Care follow-up is now asked with Request a change, so it isn't sent from here. Choose another type to send this here.");
  expect(screen.getByTestId("owner-request-submit")).toBeDisabled();
  fireEvent.change(screen.getByTestId("owner-request-drawer-type"), { target: { value: "question" } });
  expect(screen.queryByTestId("owner-request-drawer-retired")).not.toBeInTheDocument();
  expect(screen.getByTestId("owner-request-submit")).toBeEnabled();
  expect(screen.getByTestId("owner-request-drawer-message")).toHaveValue("Check the left fore");
  expect(api.post).not.toHaveBeenCalled();
});

test("a minor owner sees the change requests list, but no Request a change: the services read answers 403", async () => {
  // A minor's list is empty in practice: they can't ask, and a lessee's requests are relayed to their guardians.
  // Their page has no Ask the barn at all (owner_writes_closed), as today.
  serve({ "/horse-ledger/horse/owner-summary": () => ({ data: { ...summary(), owner_writes_closed: true } }),
    [LIST]: () => ({ data: { items: [] } }),
    [SERVICES]: () => Promise.reject(failure(403, "A minor's request is made by their guardian")) });
  render(page()); await settled();
  expect(await within(screen.getByTestId("owner-change-request-list")).findByText("No change requests were returned for this horse.")).toBeInTheDocument();
  expect(screen.queryByTestId("owner-change-requests")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Request a change" })).not.toBeInTheDocument();
  expect(screen.queryByTestId("owner-request-ask-button")).not.toBeInTheDocument();
  expect(screen.queryByText(/A minor's request/)).not.toBeInTheDocument();
  expect(screen.queryByTestId("owner-change-requests-asking-failed")).not.toBeInTheDocument();
});

test("a services read that fails is not off: it says Request a change couldn't be checked, and Try again reads it again", async () => {
  let answer = () => Promise.reject(failure(500));
  serve({ [LIST]: () => ({ data: { items: [request()] } }), [SERVICES]: () => answer() });
  render(page()); await settled();
  const failed = await screen.findByTestId("owner-change-requests-asking-failed");
  expect(failed).toHaveTextContent("Whether you can request a change here could not be checked. Try again in a moment.");
  expect(screen.queryByTestId("owner-change-request-open")).not.toBeInTheDocument();
  expect(within(screen.getByTestId("owner-change-request-list")).getByText("Half ration while on box rest")).toBeInTheDocument();
  await openDrawer();
  expect(typeOptions()).toEqual(["question", "care_follow_up", "appointment_request", "other"]);   // nothing shows, so nothing narrows
  fireEvent.click(screen.getByTestId("owner-request-drawer-close"));
  answer = async () => ({ data: { items: [CLIP] } });   // a 200 that doesn't say who asks is still a failed read
  fireEvent.click(within(failed).getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(servicesRead()).toHaveLength(2));
  expect(screen.getByTestId("owner-change-requests-asking-failed")).toBeInTheDocument();
  answer = asks();
  fireEvent.click(within(screen.getByTestId("owner-change-requests-asking-failed")).getByRole("button", { name: "Try again" }));
  expect(await screen.findByTestId("owner-change-request-open")).toBeInTheDocument();
  expect(screen.queryByTestId("owner-change-requests-asking-failed")).not.toBeInTheDocument();
});

test("a refresh that fails keeps the list and a form holding an unclear send, and says so", async () => {
  serve(on([request()]));
  render(page()); await settled();
  fireEvent.change(await openForm(), { target: { value: "Extra hay at night" } });
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  fireEvent.click(screen.getByRole("button", { name: "Send request" }));
  await screen.findByRole("button", { name: "Check this request" });
  routes[LIST] = () => Promise.reject(failure(500));
  routes[SERVICES] = () => Promise.reject(failure(403, "Only the horse's owner or guardian can make this request"));
  fireEvent.click(screen.getByRole("button", { name: "Refresh requests" }));
  expect(await screen.findByTestId("owner-change-requests-refresh-failed")).toHaveTextContent(
    "The change requests could not be refreshed. What shows here is from the last read.");
  expect(screen.getByRole("button", { name: "Check this request" })).toBeInTheDocument();
  expect(within(screen.getByTestId("owner-change-request-list")).getByText("Half ration while on box rest")).toBeInTheDocument();
  expect(screen.queryByTestId("owner-change-requests-failed")).not.toBeInTheDocument();
  routes[LIST] = () => ({ data: { items: [request()] } });
  fireEvent.click(within(screen.getByTestId("owner-change-requests-refresh-failed")).getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(screen.queryByTestId("owner-change-requests-refresh-failed")).not.toBeInTheDocument());
  expect(screen.getByRole("button", { name: "Check this request" })).toBeInTheDocument();
  // The open form still shows, so Ask the barn stays narrowed, though the services read now refuses.
  await openDrawer();
  expect(typeOptions()).toEqual(["question", "other"]);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a withdrawal with no clear answer says so, and nothing is sent again", async () => {
  serve(on([request()]));
  render(page()); await settled();
  const mine = await screen.findByTestId("owner-change-request-cor_1");
  fireEvent.click(within(mine).getByRole("button", { name: "Withdraw request" }));
  api.post.mockRejectedValueOnce(failure(502));
  fireEvent.click(within(mine).getByRole("button", { name: "Yes, withdraw it" }));
  expect(await within(mine).findByRole("alert")).toHaveTextContent(
    "The withdrawal could not be confirmed. Refresh the requests to see where it stands; nothing is sent again on its own.");
  expect(screen.getByTestId("care-request-status-cor_1")).not.toHaveTextContent("Withdrawn");
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("the services read's 404 says change requests can't be made now, and offers no form", async () => {
  serve(on([]));
  render(page()); await settled();
  routes[SERVICES] = () => Promise.reject(failure(404, "Not Found"));   // the switch went off after the first read
  fireEvent.click(await screen.findByTestId("owner-change-request-open"));
  expect(await screen.findByRole("alert")).toHaveTextContent(/^Change requests can't be made for this horse now\.$/);
  expect(screen.queryByRole("button", { name: "Send request" })).not.toBeInTheDocument();
});

describe("a second click before the screen updates sends nothing twice", () => {
  test("withdraw", async () => {
    serve(on([request()]));
    api.post.mockImplementation(() => new Promise(() => {}));
    render(page()); await settled();
    const mine = await screen.findByTestId("owner-change-request-cor_1");
    fireEvent.click(within(mine).getByRole("button", { name: "Withdraw request" }));
    const yes = within(mine).getByRole("button", { name: "Yes, withdraw it" });
    act(() => {
      fireEvent.click(yes);
      expect(yes).toBeEnabled();   // the screen hasn't updated: only the send's own guard stops a second one
      fireEvent.click(yes);
    });
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("Send request", async () => {
    serve(on([]));
    api.post.mockImplementation(() => new Promise(() => {}));
    render(page()); await settled();
    fireEvent.change(await openForm(), { target: { value: "Extra hay at night" } });
    const send = screen.getByRole("button", { name: "Send request" });
    act(() => {
      fireEvent.click(send);
      expect(send).toBeEnabled();
      fireEvent.click(send);
    });
    expect(api.post).toHaveBeenCalledTimes(1);
  });
});

test("a request the reader didn't make names who made it", () => {
  const other = request({ requested_by: { user_id: "someone", name: "Cora Coowner" } });
  const view = render(<CareOwnerRequestDetails item={other} audience="owner" mine={false} />);
  expect(screen.getByText(/by Cora Coowner/)).toBeInTheDocument();
  view.rerender(<CareOwnerRequestDetails item={request()} audience="owner" />);
  expect(screen.queryByText(/ by /)).not.toBeInTheDocument();
  // A lessee reading their own request: unnamed, and marked as a lessee's.
  view.rerender(<CareOwnerRequestDetails item={request({ requested_as: "lessee", requested_by: { user_id: "lessee-1", name: "Lee Lessee" } })} audience="owner" />);
  expect(screen.getByText(/, as the horse's lessee/)).toBeInTheDocument();
  expect(screen.queryByText(/ by /)).not.toBeInTheDocument();
});
