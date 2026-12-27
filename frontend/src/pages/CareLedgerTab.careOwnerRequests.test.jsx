// FF-11-R002/R007/R008, barn side: typed owner care requests on the horse's Care ledger tab. Shapes as
// backend/core/care_owner_requests.py returns them (tests/test_care_owner_request*.py).
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
let mockActor = { id: "mgr-1", barn_id: "barn", role: "barn_manager" };
let mockEditor;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => mockActor.barn_id } }));
jest.mock("../lib/writeQueue", () => ({ enqueue: jest.fn(), prepareDailyCheckKey: jest.fn(), subscribe: () => () => {} }));
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: () => {
  if (!mockEditor) {
    mockEditor = { disabled: false, locked: false, pending: null, busy: false, recovery: { status: "inactive" }, requestConfig: {},
      capture: () => () => true, guardLeave: (action) => action(), execute: jest.fn(), read: (...a) => require("../lib/api").api.get(...a) };
  }
  return mockEditor;
} }));
import { api } from "../lib/api";
import CareLedgerTab, { CareOwnerRequestsSection } from "./CareLedgerTab";

const LIST = "/horses/h1/care-requests";
const ENDED_NOTE = "The requested dates have passed. Nothing went back to the earlier care and nothing was marked done on its own; the barn reviews what happens next.";
const request = (over = {}) => ({ id: "cor_1", horse_id: "h1", category: "care_change", details: "Half ration while on box rest", duration: "ongoing",
  temporary: null, service: null, visibility: null, price: null, attachments: [], status: "submitted", requested_by: { user_id: "owner-1", name: "Olive Owner" },
  created_at: "2026-11-01T10:00:00+00:00", closed: null,
  status_history: [{ status: "submitted", at: "2026-11-01T10:00:00+00:00", by: "owner-1" }], temporary_state: null, ...over });
const ledger = (extra) => ({ horse: { id: "h1", name: "Comet" }, view: "staff", profile: {}, daily_checks: [], alerts: [], history: [], ...extra });
const failure = (status, detail = "Server error") => Object.assign(new Error(String(status)), { response: { status, data: { detail } } });
let routes;
const show = (extra = {}, data = ledger()) => {
  routes = { "/horse-ledger/h1": () => ({ data }), "/horse-ledger/h1/owner-service-requests": () => ({ data: { items: [] } }), ...extra };
  api.get.mockImplementation(async (url) => {
    if (routes[url]) return routes[url]();
    if (url.startsWith("/horse-ledger/")) return { data: { items: [] } };
    throw failure(404, "Not Found");   // every other read, as with the switch off
  });
  return render(<MemoryRouter><CareLedgerTab horseId="h1" /></MemoryRouter>);
};
const loaded = () => waitFor(() => expect(api.get.mock.calls.some(([url]) => url === LIST)).toBe(true));
const row = (id = "cor_1") => screen.findByTestId(`barn-care-request-${id}`);

beforeEach(() => { jest.clearAllMocks(); mockActor = { id: "mgr-1", barn_id: "barn", role: "barn_manager" }; });

test("off (404): nothing new shows, and the existing owner requests section keeps working", async () => {
  show();
  await loaded(); await act(async () => {});
  expect(await screen.findByTestId("horse-ledger-section-owner_requests")).toBeInTheDocument();
  expect(api.get.mock.calls.some(([url]) => url === "/horse-ledger/h1/owner-service-requests")).toBe(true);
  expect(screen.queryByTestId("horse-ledger-section-care_owner_requests")).not.toBeInTheDocument();
  expect(screen.queryByText("Owner Care Requests")).not.toBeInTheDocument();
});

test("a 500 on the list read is not treated as off: it says so and can be tried again", async () => {
  let answer = () => Promise.reject(failure(500));
  show({ [LIST]: () => answer() });
  expect(await screen.findByText("Owner care requests could not be loaded. Try again in a moment.")).toBeInTheDocument();
  answer = async () => ({ data: { items: [request()] } });
  fireEvent.click(screen.getByRole("button", { name: "Try Again" }));
  expect(await row()).toHaveTextContent("Half ration while on box rest");
});

test.each([["a groom", { role: "groom" }, ledger()], ["an owner", { role: "horse_owner" }, ledger({ view: "owner" })]])(
  "%s sees no barn actions and the list is never read", async (_, actor, data) => {
    mockActor = { ...mockActor, id: "someone", ...actor };
    show({ [LIST]: () => ({ data: { items: [request()] } }) }, data);
    await waitFor(() => expect(api.get).toHaveBeenCalledWith("/horse-ledger/h1", expect.anything()));
    await act(async () => {});
    expect(screen.queryByTestId("horse-ledger-section-care_owner_requests")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Cancel Request" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Message the Person Who Asked" })).not.toBeInTheDocument();
    expect(api.get.mock.calls.some(([url]) => url === LIST)).toBe(false);
  });

test("the horse's trainer reads the list and gets the barn actions", async () => {
  mockActor = { id: "trainer-1", barn_id: "barn", role: "trainer" };
  show({ [LIST]: () => ({ data: { items: [request()] } }) });
  const item = await row();
  expect(within(item).getByText(/by Olive Owner/)).toBeInTheDocument();
  expect(within(item).getByRole("button", { name: "Cancel Request" })).toBeInTheDocument();
  expect(within(item).getByRole("button", { name: "Message the Person Who Asked" })).toBeInTheDocument();
});

test("cancelling needs a reason: none sends nothing; with one it posts only the reason and shows it", async () => {
  show({ [LIST]: () => ({ data: { items: [request()] } }) });
  const item = await row();
  fireEvent.click(within(item).getByRole("button", { name: "Cancel Request" }));
  fireEvent.click(within(item).getByRole("button", { name: "Cancel the Request" }));
  expect(within(item).getByRole("alert")).toHaveTextContent("A reason is required to cancel a request.");
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.change(within(item).getByRole("textbox", { name: /Reason/ }), { target: { value: "  The vet advised against it.  " } });
  api.post.mockResolvedValueOnce({ data: { replayed: false, request: request({ status: "cancelled",
    closed: { status: "cancelled", at: "2026-11-02T10:00:00+00:00", by: { user_id: "mgr-1", name: "Mia Manager" }, reason: "The vet advised against it." } }) } });
  fireEvent.click(within(item).getByRole("button", { name: "Cancel the Request" }));
  await waitFor(() => expect(screen.getByTestId("care-request-status-cor_1")).toHaveTextContent("Cancelled"));
  expect(api.post).toHaveBeenCalledWith("/horses/h1/care-requests/cor_1/cancel", { reason: "The vet advised against it." },
    expect.objectContaining({ _expectedUser: "mgr-1", _expectedBarn: "barn" }));
  expect(screen.getByTestId("care-request-cancelled-cor_1")).toHaveTextContent("Reason: The vet advised against it.");
  expect(within(item).queryByRole("button", { name: "Cancel Request" })).not.toBeInTheDocument();
});

test("a refused cancel shows the server's words", async () => {
  show({ [LIST]: () => ({ data: { items: [request()] } }) });
  const item = await row();
  fireEvent.click(within(item).getByRole("button", { name: "Cancel Request" }));
  fireEvent.change(within(item).getByRole("textbox", { name: /Reason/ }), { target: { value: "No longer needed" } });
  api.post.mockRejectedValueOnce(failure(409, { code: "care_request_closed", message: "This request is already withdrawn; nothing changed." }));
  fireEvent.click(within(item).getByRole("button", { name: "Cancel the Request" }));
  expect(await within(item).findByRole("alert")).toHaveTextContent("This request is already withdrawn; nothing changed.");
});

test("the end review needs an outcome and a note, and posts them", async () => {
  const ended = request({ duration: "temporary", temporary: { start_date: "2026-11-10", end_date: "2026-11-24", timezone: "America/New_York", afterward: "review" },
    temporary_state: { phase: "ended", today: "2026-11-25", afterward: "review", review_required: true, end_review: null, note: ENDED_NOTE } });
  show({ [LIST]: () => ({ data: { items: [ended] } }) });
  const item = await row();
  expect(screen.getByTestId("care-request-review-required-cor_1")).toHaveTextContent("Review required");
  expect(within(item).getByText(ENDED_NOTE)).toBeInTheDocument();
  fireEvent.click(within(item).getByRole("button", { name: "Record the End Review" }));
  fireEvent.click(within(item).getByRole("button", { name: "Record the Review" }));
  expect(within(item).getByRole("alert")).toHaveTextContent("Choose what followed the end of the dates.");
  fireEvent.click(within(item).getByRole("radio", { name: "No change is needed" }));
  fireEvent.click(within(item).getByRole("button", { name: "Record the Review" }));
  expect(within(item).getByRole("alert")).toHaveTextContent("A note is required.");
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.change(within(item).getByRole("textbox", { name: /Note/ }), { target: { value: "Back on the usual ration." } });
  api.post.mockResolvedValueOnce({ data: { replayed: false, request: { ...ended, temporary_state: { ...ended.temporary_state, review_required: false,
    end_review: { outcome: "no_change", note: "Back on the usual ration.", at: "2026-11-26T09:00:00+00:00", by: { user_id: "mgr-1", name: "Mia Manager" } } } } } });
  fireEvent.click(within(item).getByRole("button", { name: "Record the Review" }));
  expect(await screen.findByTestId("care-request-end-review-cor_1")).toHaveTextContent("Mia Manager reviewed the end: no change is needed.");
  expect(api.post).toHaveBeenCalledWith("/horses/h1/care-requests/cor_1/end-review", { outcome: "no_change", note: "Back on the usual ration." }, expect.anything());
  expect(within(item).queryByRole("button", { name: "Record the End Review" })).not.toBeInTheDocument();
});

const DRAFT = { care_owner_request_id: "cor_1", horse_id: "h1", subject: "Care request (care change) for Comet", recipient_context_version: "v1",
  suggested_recipient_ids: ["owner-1"], contacts: [
    { user_id: "owner-1", name: "Olive Owner", role: "horse_owner", relation: "owner", through_guardian: false, required_guardians: [] },
    { user_id: "trainer-1", name: "Tess Trainer", role: "trainer", relation: "trainer", through_guardian: false, required_guardians: [] }] };

test("messaging the person who asked: the draft's suggested contact is chosen, and an unclear send is checked before any resend", async () => {
  show({ [LIST]: () => ({ data: { items: [request()] } }), "/horses/h1/care-requests/cor_1/messages/draft": () => ({ data: DRAFT }) });
  const item = await row();
  fireEvent.click(within(item).getByRole("button", { name: "Message the Person Who Asked" }));
  expect(await within(item).findByText(`Subject: ${DRAFT.subject}`)).toBeInTheDocument();
  expect(within(item).getByRole("checkbox", { name: /Olive Owner/ })).toBeChecked();
  expect(within(item).getByRole("checkbox", { name: /Tess Trainer/ })).not.toBeChecked();
  fireEvent.click(within(item).getByRole("button", { name: "Send Message" }));
  expect(within(item).getByRole("alert")).toHaveTextContent("Write the message before sending.");
  fireEvent.change(within(item).getByRole("textbox", { name: "Message" }), { target: { value: "Friday works for the change." } });
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  fireEvent.click(within(item).getByRole("button", { name: "Send Message" }));
  expect(await within(item).findByText(/couldn't confirm the message was sent/)).toBeInTheDocument();
  const [path, sent] = api.post.mock.calls[0];
  expect(path).toBe("/horses/h1/care-requests/cor_1/messages");
  expect(sent).toEqual({ selected_recipient_ids: ["owner-1"], recipient_context_version: "v1", body: "Friday works for the change.", request_id: expect.any(String) });
  expect(within(item).queryByRole("button", { name: "Send It Again" })).not.toBeInTheDocument();
  fireEvent.click(within(item).getByRole("button", { name: "Check the Message" }));
  expect(await within(item).findByText(/No send was recorded with this reference yet/)).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith(`/messages/send-receipts/${sent.request_id}`, expect.anything());
  expect(api.post).toHaveBeenCalledTimes(1);   // never sent again on its own
  api.post.mockResolvedValueOnce({ data: { id: "msg-1", subject: DRAFT.subject } });
  fireEvent.click(within(item).getByRole("button", { name: "Send It Again" }));
  expect(await within(item).findByText("Message sent.")).toBeInTheDocument();
  expect(api.post.mock.calls[1][1]).toEqual(sent);   // the same request_id: a replay, never a second message
});

test("a message receipt that says completed finishes the send with no second post", async () => {
  show({ [LIST]: () => ({ data: { items: [request()] } }), "/horses/h1/care-requests/cor_1/messages/draft": () => ({ data: DRAFT }) });
  const item = await row();
  fireEvent.click(within(item).getByRole("button", { name: "Message the Person Who Asked" }));
  fireEvent.change(await within(item).findByRole("textbox", { name: "Message" }), { target: { value: "Noted." } });
  api.post.mockRejectedValueOnce(failure(503));
  fireEvent.click(within(item).getByRole("button", { name: "Send Message" }));
  expect(await within(item).findByText(/couldn't confirm the message was sent/)).toBeInTheDocument();
  routes[`/messages/send-receipts/${api.post.mock.calls[0][1].request_id}`] = () => ({ data: { state: "completed", result: { id: "msg-1" } } });
  fireEvent.click(within(item).getByRole("button", { name: "Check the Message" }));
  expect(await within(item).findByText("Message sent.")).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test.each(["actor", "barn", "role"])("a late list answer after a %s change is not applied", async (kind) => {
  const pending = [];
  api.get.mockImplementation(() => new Promise((resolve) => pending.push(resolve)));
  const view = render(<CareOwnerRequestsSection horseId="h1" />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(LIST, expect.objectContaining({ _expectedUser: "mgr-1" })));
  mockActor = { ...mockActor, ...(kind === "actor" ? { id: "mgr-2" } : kind === "barn" ? { barn_id: "other-barn" } : { role: "groom" }) };
  view.rerender(<CareOwnerRequestsSection horseId="h1" />);
  await act(async () => pending.forEach((resolve) => resolve({ data: { items: [request()] } })));
  expect(screen.queryByText("Half ration while on box rest")).not.toBeInTheDocument();
  expect(screen.queryByTestId("horse-ledger-section-care_owner_requests")).not.toBeInTheDocument();
});

test("a late cancel answer after a lock is not applied, and a second click sends nothing", async () => {
  api.get.mockResolvedValue({ data: { items: [request()] } });
  let finish;
  api.post.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  const view = render(<CareOwnerRequestsSection horseId="h1" />);
  const item = await row();
  fireEvent.click(within(item).getByRole("button", { name: "Cancel Request" }));
  fireEvent.change(within(item).getByRole("textbox", { name: /Reason/ }), { target: { value: "No longer needed" } });
  fireEvent.click(within(item).getByRole("button", { name: "Cancel the Request" }));
  fireEvent.submit(within(item).getByRole("form", { name: "Cancel this request" }));
  expect(api.post).toHaveBeenCalledTimes(1);
  mockActor = { ...mockActor, id: "mgr-2" };
  view.rerender(<CareOwnerRequestsSection horseId="h1" />);
  expect(screen.queryByTestId("barn-care-request-cor_1")).not.toBeInTheDocument();
  await act(async () => finish({ data: { replayed: false, request: request({ status: "cancelled" }) } }));
  expect(screen.queryByText("Cancelled")).not.toBeInTheDocument();
});

// The message receipt's answers, as core/communication_commands.py message_receipt returns them.
const PENDING = { state: "pending", message: "The send outcome is not yet confirmed." };
const DECLINED = { state: "rejected", message: "The send was declined. Review the current recipient and guardian requirements before sending again." };
async function unclearSend(item, words = "Friday works.") {
  fireEvent.click(within(item).getByRole("button", { name: "Message the Person Who Asked" }));
  fireEvent.change(await within(item).findByRole("textbox", { name: "Message" }), { target: { value: words } });
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  fireEvent.click(within(item).getByRole("button", { name: "Send Message" }));
  await within(item).findByText(/couldn't confirm the message was sent/);
  return api.post.mock.calls[0][1].request_id;
}

test("a receipt that is still pending offers Check again and Close, and closing says the message may have gone", async () => {
  show({ [LIST]: () => ({ data: { items: [request()] } }), "/horses/h1/care-requests/cor_1/messages/draft": () => ({ data: DRAFT }) });
  const item = await row();
  const id = await unclearSend(item);
  routes[`/messages/send-receipts/${id}`] = () => ({ data: PENDING });
  fireEvent.click(within(item).getByRole("button", { name: "Check the Message" }));
  expect(await within(item).findByRole("alert")).toHaveTextContent(/^The send outcome is not yet confirmed\.$/);
  expect(within(item).getByRole("button", { name: "Check the Message" })).toBeInTheDocument();
  expect(within(item).queryByRole("button", { name: "Send It Again" })).not.toBeInTheDocument();
  // The request's messages can be read beside the open panel: that is where a send that went shows.
  expect(within(item).getByRole("button", { name: "Messages About This Request" })).toBeInTheDocument();
  fireEvent.click(within(item).getByRole("button", { name: "Close" }));
  expect(within(item).getByRole("status")).toHaveTextContent(
    "The last message may have been sent. Open Messages About This Request to see what was sent before writing again.");
  expect(within(item).queryByRole("form", { name: "Message the person who asked" })).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a declined receipt shows the server's words and lets a new message be written", async () => {
  show({ [LIST]: () => ({ data: { items: [request()] } }), "/horses/h1/care-requests/cor_1/messages/draft": () => ({ data: DRAFT }) });
  const item = await row();
  const id = await unclearSend(item);
  routes[`/messages/send-receipts/${id}`] = () => ({ data: DECLINED });
  fireEvent.click(within(item).getByRole("button", { name: "Check the Message" }));
  expect(await within(item).findByRole("alert")).toHaveTextContent(DECLINED.message);
  expect(within(item).getByRole("button", { name: "Send Message" })).toBeInTheDocument();
  expect(within(item).queryByRole("button", { name: "Check the Message" })).not.toBeInTheDocument();
  fireEvent.click(within(item).getByRole("button", { name: "Close" }));
  expect(within(item).queryByRole("status")).not.toBeInTheDocument();   // nothing is left unclear
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a 409 for changed contacts shows the server's words and reads the draft's contacts again", async () => {
  const drafts = [DRAFT, { ...DRAFT, recipient_context_version: "v2", suggested_recipient_ids: ["owner-1"], contacts: [DRAFT.contacts[0]] }];
  let reads = 0;
  show({ [LIST]: () => ({ data: { items: [request()] } }), "/horses/h1/care-requests/cor_1/messages/draft": () => ({ data: drafts[Math.min(reads++, 1)] }) });
  const item = await row();
  fireEvent.click(within(item).getByRole("button", { name: "Message the Person Who Asked" }));
  fireEvent.change(await within(item).findByRole("textbox", { name: "Message" }), { target: { value: "Friday works." } });
  fireEvent.click(within(item).getByRole("checkbox", { name: /Tess Trainer/ }));
  api.post.mockRejectedValueOnce(failure(409, "Care contacts changed. Review the current recipients before sending; your draft remains held."));
  fireEvent.click(within(item).getByRole("button", { name: "Send Message" }));
  expect(await within(item).findByRole("alert")).toHaveTextContent(
    "Care contacts changed. Review the current recipients before sending; your draft remains held.");
  await waitFor(() => expect(within(item).queryByRole("checkbox", { name: /Tess Trainer/ })).not.toBeInTheDocument());
  expect(reads).toBe(2);
  expect(within(item).getByRole("checkbox", { name: /Olive Owner/ })).toBeChecked();
  expect(within(item).getByRole("textbox", { name: "Message" })).toHaveValue("Friday works.");   // the words are kept
  api.post.mockResolvedValueOnce({ data: { id: "msg-1", subject: DRAFT.subject } });
  fireEvent.click(within(item).getByRole("button", { name: "Send Message" }));
  expect(await within(item).findByText("Message sent.")).toBeInTheDocument();
  expect(api.post.mock.calls[1][1]).toEqual(expect.objectContaining({ selected_recipient_ids: ["owner-1"], recipient_context_version: "v2" }));
  expect(api.post.mock.calls[1][1].request_id).not.toBe(api.post.mock.calls[0][1].request_id);   // a refused send stored nothing
});

test("messages about a lessee's request: the control stays, and the server's 409 says why nothing can be sent", async () => {
  const held = { code: "lessee_request_messages_held",
    message: "Messages about a lessee's request are not available yet. The owner is told of the request and of each change; nothing was sent." };
  show({ [LIST]: () => ({ data: { items: [request({ requested_as: "lessee", requested_by: { user_id: "lessee-1", name: "Lee Lessee" } })] } }),
    "/horses/h1/care-requests/cor_1/messages/draft": () => Promise.reject(failure(409, held)) });
  const item = await row();
  expect(within(item).getByText(/by Lee Lessee, as the horse's lessee/)).toBeInTheDocument();
  fireEvent.click(within(item).getByRole("button", { name: "Message the Person Who Asked" }));
  expect(await within(item).findByRole("alert")).toHaveTextContent(held.message);
  expect(within(item).queryByRole("button", { name: "Try Again" })).not.toBeInTheDocument();   // asking again gets the same answer
  expect(within(item).queryByRole("button", { name: "Send Message" })).not.toBeInTheDocument();
  fireEvent.click(within(item).getByRole("button", { name: "Close" }));
  expect(within(item).getByRole("button", { name: "Message the Person Who Asked" })).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});
