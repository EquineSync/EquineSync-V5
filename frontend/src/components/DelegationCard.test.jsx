// G1 WS-E (ES-FEAT-IDENTITY-012): a manager delegates a capability to a named person for a window with a reason.
// FF-04-R004 PR 2: with offers on (the listing says acceptance_required), a delegation is an offer the person it names
// accepts or declines here, and the delegator or a manager can withdraw it; with them off the card is as it was.
import React from "react";
const mockAccessExecute = jest.fn();
const mockRefreshSource = jest.fn();
// The hook's review fetch, as useCareEditor.reviewSource: (setSourceReview, enabled, options) => Promise<boolean>. Like the
// hook, it fetches nothing for an editor that is off, and decides when the record arrives whether it quietly becomes the
// baseline (mockAcceptQuiet): only with no command pending and the caller's acceptIf true at that moment.
const mockReviewSource = jest.fn();
const mockAcceptQuiet = jest.fn();
const mockArrive = (set, enabled, options, value = { source_version: "after-answer", review: [] }) => {
  if (!enabled) return false;
  if (!mockEditorState.pending && options && typeof options.acceptIf === "function" && options.acceptIf()) { mockAcceptQuiet(value); return true; }
  set(value); return true;
};
const mockScope = { _expectedUser: "me", _expectedBarn: "barn" };
const mockEditorState = { pending: null, busy: false, current: true };  // current: what the hook's capture() reports
const mockAccessForms = {};
// The hook's review is state, as in useCareEditor: reviewSource fetches the current record into sourceReview (shown by
// CareEditorStatus), and acceptReviewedSource makes it the baseline and closes the review.
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: options => {
  const { useState } = require("react");
  const [sourceReview, setSourceReview] = useState(null);
  mockAccessForms[options.name] = options;
  return { disabled: false, locked: false, pending: mockEditorState.pending, busy: mockEditorState.busy, recovery: { status: "ready" }, read: require("../lib/api").api.get, refreshSource: mockRefreshSource,
    capture: () => () => mockEditorState.current,
    sourceReview, reviewSource: (opts) => mockReviewSource(setSourceReview, Boolean(options.enabled), opts), acceptReviewedSource: () => setSourceReview(null), requestConfig: mockScope,
    guardLeave: action => action(), execute: async (action, data) => { const result = await mockAccessExecute(action, data); if (result) await options.onSuccess?.(result.data, action); return result; }
  };
} }));
beforeEach(() => { mockAccessExecute.mockReset(); mockAccessExecute.mockResolvedValue({ data: { ok: true } }); });
// The signed-in user, as AuthContext gives it: refreshMe reads /auth/me again (limit 13 of #1778). null: no provider.
const mockAuth = { current: null };
jest.mock("../context/AuthContext", () => ({ useAuth: () => mockAuth.current }));
beforeEach(() => { mockAuth.current = { user: { id: "me" }, refreshMe: jest.fn().mockResolvedValue(null) }; });

import { act, render, screen, fireEvent, waitFor } from "@testing-library/react";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
// The session and barn the client holds now (lib/api.js sessionIdentity and activeBarn), for the lead's B04 on #1870.
const mockSession = { userId: "me", barn: null };
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s,
  sessionIdentity: { get: () => (mockSession.userId ? { userId: mockSession.userId, barnId: "barn" } : null) },
  activeBarn: { get: () => mockSession.barn } }));
beforeEach(() => { mockSession.userId = "me"; mockSession.barn = null; });
import { api } from "../lib/api";
import { toast } from "sonner";
import DelegationCard from "./DelegationCard";

const INTRO_OFF = "Hand one of your capabilities to a named person for a window, with a reason. It applies on their next request and ends on the date or when you revoke it. Nothing here changes anyone's role.";
const offer = (extra = {}) => ({ id: "d2", from_name: "Ada", to_name: "Gus", capabilities: ["incident:resolve"], starts_at: "2026-12-01", ends_at: "2026-12-05", reason: "Show weekend", status: "pending", live: false, lapsed: false, can_respond: false, can_withdraw: false, ...extra });
const listing = (data) => api.get.mockImplementation((url) => url === "/delegations"
  ? Promise.resolve({ data: { can_delegate: false, active_for_me: [], delegable_capabilities: [], delegations: [], ...data } })
  : url === "/staff-portal/staff-directory" ? Promise.resolve({ data: [{ id: "g1", full_name: "Gus Groom", role: "groom" }] })
  : Promise.resolve({ data: [] }));
const listed = () => api.get.mock.calls.filter(([url]) => url === "/delegations").length;
beforeEach(() => { api.get.mockReset(); api.post.mockReset(); toast.success.mockReset(); toast.error.mockReset(); mockRefreshSource.mockReset(); mockReviewSource.mockReset(); mockAcceptQuiet.mockReset(); mockEditorState.pending = null; mockEditorState.busy = false; mockEditorState.current = true;
  mockReviewSource.mockImplementation(async (set, enabled, opts) => mockArrive(set, enabled, opts)); });
const deferred = () => { let resolve; const promise = new Promise((r) => { resolve = r; }); return { promise, resolve }; };

test("delegates incident resolution to a groom until a date, with a reason", async () => {
  api.get.mockImplementation((url) => {
    if (url === "/delegations") return Promise.resolve({ data: { can_delegate: true, active_for_me: [], delegable_capabilities: ["incident:resolve", "training:write"], delegations: [{ id: "d1", from_name: "Ada", to_name: "Gus", capabilities: ["training:write"], starts_at: "2026-09-20", ends_at: "2026-09-27", reason: "Cover", status: "active", live: true }] } });
    if (url === "/staff-portal/staff-directory") return Promise.resolve({ data: [{ id: "g1", full_name: "Gus Groom", role: "groom" }] });
    return Promise.resolve({ data: [] });
  });
  api.post.mockResolvedValue({ data: {} });
  render(<DelegationCard />);
  expect(await screen.findByTestId("delegation-d1")).toHaveTextContent("Ada → Gus: training write");
  fireEvent.change(screen.getByTestId("delegation-to"), { target: { value: "g1" } });
  fireEvent.click(screen.getByTestId("delegation-cap-incident:resolve"));
  fireEvent.change(screen.getByTestId("delegation-until"), { target: { value: "2026-10-01T18:00" } });
  fireEvent.change(screen.getByTestId("delegation-reason"), { target: { value: "Show weekend" } });
  fireEvent.click(screen.getByTestId("delegation-submit"));
  await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledWith("grant", expect.objectContaining({ to_user_id: "g1", capabilities: ["incident:resolve"], reason: "Show weekend" })));
  expect(mockAccessExecute.mock.calls[0][1].ends_at).toMatch(/^2026-10-0/);
});

test("a groom sees what was delegated to them and no form", async () => {
  api.get.mockImplementation((url) => url === "/delegations" ? Promise.resolve({ data: { can_delegate: false, active_for_me: ["incident:resolve"], delegable_capabilities: [], delegations: [] } }) : Promise.resolve({ data: [] }));
  render(<DelegationCard />);
  expect(await screen.findByTestId("delegation-active-for-me")).toHaveTextContent("incident resolve");
  expect(screen.queryByTestId("delegation-form")).not.toBeInTheDocument();
});

test("with offers off, the card is as it was: its copy, its toast, and Revoke only on an active delegation", async () => {
  listing({ can_delegate: true, delegable_capabilities: ["incident:resolve"], delegations: [{ id: "d1", from_name: "Ada", to_name: "Gus", capabilities: ["training:write"], starts_at: "2026-09-20", ends_at: "2026-09-27", reason: "Cover", status: "active", live: true }] });
  render(<DelegationCard />);
  expect(await screen.findByText(INTRO_OFF)).toBeInTheDocument();
  expect(screen.getByTestId("delegation-revoke-d1")).toBeInTheDocument();
  expect(screen.queryByTestId("delegation-accept-d1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("delegation-withdraw-d1")).not.toBeInTheDocument();
  fireEvent.change(screen.getByTestId("delegation-to"), { target: { value: "g1" } });
  fireEvent.click(screen.getByTestId("delegation-cap-incident:resolve"));
  fireEvent.change(screen.getByTestId("delegation-until"), { target: { value: "2026-10-01T18:00" } });
  fireEvent.change(screen.getByTestId("delegation-reason"), { target: { value: "Show weekend" } });
  fireEvent.click(screen.getByTestId("delegation-submit"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Delegated; it applies on their next request"));
});

test("with offers on, the copy and the toast say a delegation applies once it is accepted", async () => {
  listing({ acceptance_required: true, can_delegate: true, delegable_capabilities: ["incident:resolve"] });
  render(<DelegationCard />);
  expect(await screen.findByText("Offer one or more of your capabilities to a named person for a window, with a reason. It applies once they accept it, while you are a current member here, and ends on the date or when you revoke it. An offer nobody answers lapses at that date. Nothing here changes anyone's role.")).toBeInTheDocument();
  expect(screen.getByTestId("delegation-submit")).toHaveTextContent("Offer");
  fireEvent.change(screen.getByTestId("delegation-to"), { target: { value: "g1" } });
  fireEvent.click(screen.getByTestId("delegation-cap-incident:resolve"));
  fireEvent.change(screen.getByTestId("delegation-until"), { target: { value: "2026-12-01T18:00" } });
  fireEvent.change(screen.getByTestId("delegation-reason"), { target: { value: "Show weekend" } });
  fireEvent.click(screen.getByTestId("delegation-submit"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Offered; it applies once they accept it"));
});

test("the person an offer names accepts it, and the list reloads", async () => {
  listing({ acceptance_required: true, delegations: [offer({ can_respond: true })] });
  api.post.mockResolvedValue({ data: { id: "d2", status: "active" } });
  render(<DelegationCard />);
  expect(await screen.findByTestId("delegation-d2")).toHaveTextContent("offered, not answered");
  expect(screen.queryByTestId("delegation-withdraw-d2")).not.toBeInTheDocument();
  const before = listed();
  fireEvent.click(screen.getByTestId("delegation-accept-d2"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/delegations/d2/respond", { decision: "accept" }, mockScope));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Accepted"));
  await waitFor(() => expect(listed()).toBeGreaterThan(before));
  expect(mockAccessExecute).not.toHaveBeenCalled();
  // The answer changed a row the editor reviews, so the card asks for the current record for review; for someone who
  // cannot delegate the editor is off, so nothing is fetched, opened or accepted.
  expect(mockReviewSource).toHaveBeenCalledTimes(1);
  await act(async () => {});
  expect(mockAcceptQuiet).not.toHaveBeenCalled();
  expect(screen.queryByTestId("care-source-review")).not.toBeInTheDocument();
  expect(mockRefreshSource).not.toHaveBeenCalled();
});

test("the person an offer names declines it, with a reason or without one", async () => {
  listing({ acceptance_required: true, delegations: [offer({ can_respond: true })] });
  api.post.mockResolvedValue({ data: { id: "d2", status: "declined" } });
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-decline-d2"));
  fireEvent.change(screen.getByLabelText("Reason for declining (optional)"), { target: { value: "Away that week" } });
  fireEvent.click(screen.getByTestId("delegation-decline-confirm-d2"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/delegations/d2/respond", { decision: "decline", reason: "Away that week" }, mockScope));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Declined"));
  expect(mockReviewSource).toHaveBeenCalledTimes(1);
  await act(async () => {});
  expect(mockAcceptQuiet).not.toHaveBeenCalled();
  expect(mockRefreshSource).not.toHaveBeenCalled();
  fireEvent.click(await screen.findByTestId("delegation-decline-d2"));
  fireEvent.click(screen.getByTestId("delegation-decline-confirm-d2"));
  await waitFor(() => expect(api.post).toHaveBeenLastCalledWith("/delegations/d2/respond", { decision: "decline" }, mockScope));
});

test("an answer the server refuses shows why", async () => {
  listing({ acceptance_required: true, delegations: [offer({ can_respond: true })] });
  api.post.mockRejectedValue({ response: { data: { detail: "This offer can no longer be accepted" } } });
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("This offer can no longer be accepted"));
  expect(toast.success).not.toHaveBeenCalled();
  expect(mockRefreshSource).not.toHaveBeenCalled();
  expect(mockReviewSource).not.toHaveBeenCalled();
  expect(mockAcceptQuiet).not.toHaveBeenCalled();
});

test("the delegator withdraws an offer not yet answered, with a reason", async () => {
  listing({ acceptance_required: true, can_delegate: true, delegations: [offer({ can_withdraw: true })] });
  render(<DelegationCard />);
  expect(await screen.findByTestId("delegation-d2")).toHaveTextContent("offered, not answered");
  expect(screen.queryByTestId("delegation-accept-d2")).not.toBeInTheDocument();
  expect(screen.queryByTestId("delegation-revoke-d2")).not.toBeInTheDocument();
  fireEvent.click(screen.getByTestId("delegation-withdraw-d2"));
  fireEvent.change(screen.getByLabelText("Reason for withdrawing the offer"), { target: { value: "Found cover" } });
  fireEvent.click(screen.getByText("Confirm withdraw"));
  await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledWith("revoke", { delegation_id: "d2", reason: "Found cover" }));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Withdrawn"));
});

test("a lapsed offer says so and can no longer be answered; a declined one says declined", async () => {
  listing({ acceptance_required: true, delegations: [offer({ lapsed: true }), offer({ id: "d3", status: "declined", decline_reason: "Away that week", lapsed: false, can_respond: undefined, can_withdraw: undefined })] });
  render(<DelegationCard />);
  expect(await screen.findByTestId("delegation-d2")).toHaveTextContent("offer lapsed");
  expect(screen.queryByTestId("delegation-accept-d2")).not.toBeInTheDocument();
  expect(screen.queryByTestId("delegation-decline-d2")).not.toBeInTheDocument();
  expect(screen.getByTestId("delegation-d3")).toHaveTextContent("declined: Away that week");
});

// Every list read answered and rendered, so an absent card is absent because of what the list said.
const settled = () => act(async () => { await Promise.all(api.get.mock.results.map((r) => r.value)); });

test("in its offers-only form the card shows only while offers are on and the person has a delegation", async () => {
  listing({ delegations: [offer({ status: "active", live: true })] });
  const off = render(<DelegationCard offersOnly />);
  await settled();
  expect(listed()).toBe(1);
  expect(screen.queryByTestId("delegation-card")).not.toBeInTheDocument();
  off.unmount();
  listing({ acceptance_required: true, delegations: [] });
  const none = render(<DelegationCard offersOnly />);
  await settled();
  expect(listed()).toBe(2);
  expect(screen.queryByTestId("delegation-card")).not.toBeInTheDocument();
  none.unmount();
  listing({ acceptance_required: true, delegations: [offer({ can_respond: true })] });
  render(<DelegationCard offersOnly />);
  expect(await screen.findByTestId("delegation-accept-d2")).toBeInTheDocument();
  expect(screen.queryByTestId("delegation-form")).not.toBeInTheDocument();
});

test("with offers off, an offer left from when they were on reads as an offer and can only be withdrawn", async () => {
  listing({ can_delegate: true, delegations: [offer({ can_withdraw: true, lapsed: undefined })] });
  render(<DelegationCard />);
  expect(await screen.findByText(INTRO_OFF)).toBeInTheDocument();
  expect(screen.getByTestId("delegation-d2")).toHaveTextContent("offered, not answered");
  expect(screen.getByTestId("delegation-withdraw-d2")).toBeInTheDocument();
  expect(screen.queryByTestId("delegation-accept-d2")).not.toBeInTheDocument();
  expect(screen.queryByTestId("delegation-decline-d2")).not.toBeInTheDocument();
});

test("with offers on, someone who cannot delegate is told what an offer to them means", async () => {
  listing({ acceptance_required: true, delegations: [offer({ can_respond: true })] });
  render(<DelegationCard />);
  expect(await screen.findByText("A delegation offered to you hands you one or more of the delegator's capabilities for a window. It grants nothing until you accept it, works only while they are a current member here, and ends on its date or when it is revoked. An offer you don't answer lapses at that date. Nothing here changes your role.")).toBeInTheDocument();
});

test("in its offers-only form the card offers no Revoke, which those roles can never use", async () => {
  listing({ acceptance_required: true, delegations: [offer({ status: "active", live: true, can_respond: undefined, can_withdraw: undefined })] });
  render(<DelegationCard offersOnly />);
  expect(await screen.findByTestId("delegation-d2")).toHaveTextContent("live");
  expect(screen.queryByTestId("delegation-revoke-d2")).not.toBeInTheDocument();
});

test("an offer ended before it was answered says ended, however it ended; one revoked after it was accepted still says revoked", async () => {
  listing({ acceptance_required: true, delegations: [
    offer({ status: "revoked", offered_at: "2026-12-01T10:00:00+00:00", revoke_reason: "Found cover", can_respond: undefined, can_withdraw: undefined }),
    offer({ id: "d4", status: "revoked", offered_at: "2026-12-01T10:00:00+00:00", accepted_at: "2026-12-01T11:00:00+00:00", revoke_reason: "Back early", can_respond: undefined, can_withdraw: undefined }),
    offer({ id: "d5", status: "revoked", revoke_reason: "Not needed", can_respond: undefined, can_withdraw: undefined })] });
  render(<DelegationCard />);
  expect(await screen.findByTestId("delegation-d2")).toHaveTextContent("ended: Found cover");
  expect(screen.getByTestId("delegation-d2")).toHaveTextContent("offer ended");
  expect(screen.getByTestId("delegation-d2")).not.toHaveTextContent("revoked");
  expect(screen.getByTestId("delegation-d4")).toHaveTextContent("revoked: Back early");
  expect(screen.getByTestId("delegation-d4")).not.toHaveTextContent("ended");
  expect(screen.getByTestId("delegation-d5")).toHaveTextContent("revoked: Not needed");
  expect(screen.getByTestId("delegation-d5")).not.toHaveTextContent("ended");
});

test("with nothing typed, a delegator's answer is followed by the current record quietly becoming the baseline", async () => {
  listing({ acceptance_required: true, can_delegate: true, delegable_capabilities: ["incident:resolve"], delegations: [offer({ can_respond: true })] });
  api.post.mockResolvedValue({ data: { id: "d2", status: "active" } });
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(mockAcceptQuiet).toHaveBeenCalledTimes(1));
  expect(mockReviewSource.mock.calls[0][2]).toEqual({ acceptIf: expect.any(Function) });
  expect(screen.queryByTestId("care-source-review")).not.toBeInTheDocument();
  expect(mockRefreshSource).not.toHaveBeenCalled();
});

test.each([["a draft typed in the form", "draft"], ["an editor action still in flight", "pending"], ["the editor busy", "busy"]])(
  "after an answer with %s, the baseline is kept (a draft sees the review; a pending or busy editor holds it)", async (_name, state) => {
    listing({ acceptance_required: true, can_delegate: true, delegable_capabilities: ["incident:resolve"], delegations: [offer({ can_respond: true })] });
    api.post.mockResolvedValue({ data: { id: "d2", status: "active" } });
    if (state === "pending") mockEditorState.pending = { request_id: "r1", action: "grant" };
    if (state === "busy") mockEditorState.busy = true;
    render(<DelegationCard />);
    await screen.findByTestId("delegation-accept-d2");
    if (state === "draft") fireEvent.change(screen.getByTestId("delegation-reason"), { target: { value: "Half typed" } });
    fireEvent.click(screen.getByTestId("delegation-accept-d2"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Accepted"));
    await waitFor(() => expect(mockReviewSource).toHaveBeenCalledTimes(1));
    await act(async () => {});
    expect(mockAcceptQuiet).not.toHaveBeenCalled();
    expect(mockRefreshSource).not.toHaveBeenCalled();
    if (state === "draft") expect(screen.getByTestId("care-source-review")).toBeInTheDocument();
  });

// The acting lead's review on #1778 (30 Nov): a grant or withdrawal draft started while an answer, or the refresh after
// it, is outstanding keeps its reviewed baseline, and the current record is shown for review. Whether the fetched record
// may quietly become the baseline is decided when it arrives, from the card's state at that moment.
const answerable = () => listing({ acceptance_required: true, can_delegate: true, delegable_capabilities: ["incident:resolve"],
  delegations: [offer({ can_respond: true }), offer({ id: "d3", from_name: "Me", to_name: "Tess", can_withdraw: true })] });
const startDraft = (kind) => {
  if (kind === "grant") fireEvent.change(screen.getByTestId("delegation-reason"), { target: { value: "Started meanwhile" } });
  else { fireEvent.click(screen.getByTestId("delegation-withdraw-d3")); fireEvent.change(screen.getByLabelText("Reason for withdrawing the offer"), { target: { value: "Started meanwhile" } }); }
};
const draftKept = (kind) => kind === "grant"
  ? expect(screen.getByTestId("delegation-reason")).toHaveValue("Started meanwhile")
  : expect(screen.getByLabelText("Reason for withdrawing the offer")).toHaveValue("Started meanwhile");

test.each([["grant"], ["withdrawal"]])("a %s draft started while an answer is outstanding keeps its baseline, and the current record is shown for review", async (kind) => {
  answerable();
  const answer = deferred(); api.post.mockReturnValue(answer.promise);
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  startDraft(kind);
  await act(async () => { answer.resolve({ data: { id: "d2", status: "active" } }); });
  await waitFor(() => expect(mockReviewSource).toHaveBeenCalledTimes(1));
  expect(await screen.findByTestId("care-source-review")).toBeInTheDocument();
  expect(mockAcceptQuiet).not.toHaveBeenCalled();
  expect(mockRefreshSource).not.toHaveBeenCalled();
  draftKept(kind);
});

test.each([["grant"], ["withdrawal"], ["pending command"]])("a %s begun while the refresh after an answer is outstanding keeps the baseline", async (kind) => {
  answerable();
  api.post.mockResolvedValue({ data: { id: "d2", status: "active" } });
  const review = deferred();
  mockReviewSource.mockImplementation((set, enabled, opts) => review.promise.then((value) => mockArrive(set, enabled, opts, value)));
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(mockReviewSource).toHaveBeenCalledTimes(1));
  if (kind === "pending command") mockEditorState.pending = { request_id: "r2", action: "grant" };
  else startDraft(kind);
  await act(async () => { review.resolve({ source_version: "after-answer", review: [] }); });
  await act(async () => {});
  expect(mockAcceptQuiet).not.toHaveBeenCalled();
  expect(mockRefreshSource).not.toHaveBeenCalled();
  if (kind === "pending command") expect(screen.queryByTestId("care-source-review")).not.toBeInTheDocument();  // held: Check saved action
  else { expect(screen.getByTestId("care-source-review")).toBeInTheDocument(); draftKept(kind); }
});

// CodeRabbit on e280e202: an answer whose response was lost may have been saved, so the card reads the list again to
// show what was saved, and never sends the answer again by itself.
test("an answer whose outcome is unknown is not repeated, and the list is read again to show what was saved", async () => {
  let saved = false;
  api.get.mockImplementation((url) => url === "/delegations"
    ? Promise.resolve({ data: { acceptance_required: true, can_delegate: false, active_for_me: [], delegable_capabilities: [],
      delegations: [saved ? offer({ status: "active", live: true, can_respond: false }) : offer({ can_respond: true })] } })
    : Promise.resolve({ data: [] }));
  api.post.mockImplementation(() => { saved = true; return Promise.reject(new Error("Network Error")); });  // saved, response lost
  render(<DelegationCard />);
  expect(await screen.findByTestId("delegation-d2")).toHaveTextContent("offered, not answered");
  fireEvent.click(screen.getByTestId("delegation-accept-d2"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Could not accept"));
  await waitFor(() => expect(screen.getByTestId("delegation-d2")).toHaveTextContent("live"));
  expect(screen.queryByTestId("delegation-accept-d2")).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
});

// The lead's hold on #1778 (6 Dec): only the newest read of the list updates it or its error state, and after an answer
// a read that fails keeps the last list, unconfirmed and with its actions off, with a Check again that only reads it. A
// refusal (a 4xx other than a timeout, 408, or a throttle, 429: the hold of 6 Dec, 09:40), a change of context or a lock
// still clears the card.
const UNCONFIRMED = "The list could not be read again, so what it shows may be out of date. Check again to see what was saved.";
const page = (delegations, extra = {}) => ({ data: { acceptance_required: true, can_delegate: false, active_for_me: [], delegable_capabilities: [], delegations, ...extra } });
const settle = () => { let resolve, reject; const promise = new Promise((r, j) => { resolve = r; reject = j; }); return { promise, resolve, reject }; };
const queued = (first) => {  // the first read of the list answers at once; each later one waits to be settled
  const reads = [];
  api.get.mockImplementation((url) => {
    if (url === "/staff-portal/staff-directory") return Promise.resolve({ data: [{ id: "g1", full_name: "Gus Groom", role: "groom" }] });
    if (url !== "/delegations") return Promise.resolve({ data: [] });
    if (!reads.length) { reads.push(null); return Promise.resolve(first); }
    const read = settle(); reads.push(read); return read.promise;
  });
  return reads;
};
const answered = (id = "d2") => offer({ id, status: "active", live: true, can_respond: false });
// An answer on its way while a command (an Offer or a withdrawal) is: since the review of #1911 an accept is not sent
// while a command is out, and a command is held while an accept is (its request, then its reads, ME_WAIT_MS at most for
// those), so these overlaps send a decline, which reads nothing of the signed-in user.
const declined = (id = "d2") => offer({ id, status: "declined", can_respond: false });
const declineNow = () => { fireEvent.click(screen.getByTestId("delegation-decline-d2")); fireEvent.click(screen.getByTestId("delegation-decline-confirm-d2")); };
// Fails every read of the list from `from` on, and each read a failure leads to: a grant reloads the list twice, one
// read after the other (the editor's onSuccess, then the submit's own).
const failAll = async (reads, from, status = 503) => {
  for (let done = from; done < reads.length;) {
    const batch = reads.slice(done); done = reads.length;
    await act(async () => { for (const read of batch) read.reject({ response: { status } }); });
  }
};
const succeedAll = async (reads, from, listing) => {  // the same, each read answering with the listing
  for (let done = from; done < reads.length;) {
    const batch = reads.slice(done); done = reads.length;
    await act(async () => { for (const read of batch) read.resolve(listing); });
  }
};

test("only the newest read of the list updates it: an older reload that lands last brings back no answered offer", async () => {
  const reads = queued(page([offer({ can_respond: true }), offer({ id: "d3", can_respond: true })]));
  api.post.mockResolvedValue({ data: {} });
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(reads).toHaveLength(2));
  fireEvent.click(screen.getByTestId("delegation-accept-d3"));
  await waitFor(() => expect(reads).toHaveLength(3));
  await act(async () => { reads[2].resolve(page([answered("d2"), answered("d3")])); });
  await act(async () => { reads[1].resolve(page([answered("d2"), offer({ id: "d3", can_respond: true })])); });
  expect(screen.getByTestId("delegation-d3")).toHaveTextContent("live");
  expect(screen.queryByTestId("delegation-accept-d3")).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(2);
});

test("an older reload that fails last neither hides nor flags the newer list", async () => {
  const reads = queued(page([offer({ can_respond: true }), offer({ id: "d3", can_respond: true })]));
  api.post.mockResolvedValue({ data: {} });
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(reads).toHaveLength(2));
  fireEvent.click(screen.getByTestId("delegation-accept-d3"));
  await waitFor(() => expect(reads).toHaveLength(3));
  await act(async () => { reads[2].resolve(page([answered("d2"), answered("d3")])); });
  await act(async () => { reads[1].reject({ response: { status: 503 } }); });
  expect(screen.getByTestId("delegation-d3")).toHaveTextContent("live");
  expect(screen.queryByTestId("delegation-unconfirmed")).not.toBeInTheDocument();
});

test("an older reload that succeeds after the newest one failed changes neither the list nor its flag", async () => {
  const reads = queued(page([offer({ can_respond: true }), offer({ id: "d3", can_respond: true })]));
  api.post.mockResolvedValue({ data: {} });
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(reads).toHaveLength(2));
  fireEvent.click(screen.getByTestId("delegation-accept-d3"));
  await waitFor(() => expect(reads).toHaveLength(3));
  await act(async () => { reads[2].reject({ response: { status: 503 } }); });
  expect(screen.getByTestId("delegation-unconfirmed")).toHaveTextContent(UNCONFIRMED);
  await act(async () => { reads[1].resolve(page([answered("d2"), offer({ id: "d3", can_respond: true })])); });
  expect(screen.getByTestId("delegation-unconfirmed")).toBeInTheDocument();
  expect(screen.getByTestId("delegation-d2")).toHaveTextContent("offered, not answered");
  expect(screen.getByTestId("delegation-accept-d3")).toBeDisabled();
});

test("after an answer, a list read that fails keeps the last list, unconfirmed with its actions off, and Check again only reads it", async () => {
  const withdrawable = offer({ id: "d4", from_name: "Gus", to_name: "Ada", can_withdraw: true });
  const unanswered = offer({ id: "d3", can_respond: true });  // not answered: its actions are off only while unconfirmed
  const reads = queued(page([offer({ can_respond: true }), unanswered, withdrawable, answered("d5")]));
  api.post.mockResolvedValue({ data: {} });
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(reads).toHaveLength(2));
  await act(async () => { reads[1].reject({ response: { status: 503 } }); });
  expect(screen.getByTestId("delegation-unconfirmed")).toHaveTextContent(UNCONFIRMED);
  expect(screen.getByTestId("delegation-d2")).toHaveTextContent("offered, not answered");
  for (const id of ["delegation-accept-d2", "delegation-decline-d2", "delegation-accept-d3", "delegation-decline-d3", "delegation-withdraw-d4", "delegation-revoke-d5"]) expect(screen.getByTestId(id)).toBeDisabled();
  fireEvent.click(screen.getByTestId("delegation-accept-d2"));
  fireEvent.click(screen.getByTestId("delegation-check-again"));
  await waitFor(() => expect(reads).toHaveLength(3));
  expect(api.post).toHaveBeenCalledTimes(1);
  await act(async () => { reads[2].resolve(page([answered(), unanswered, withdrawable, answered("d5")])); });
  expect(screen.queryByTestId("delegation-unconfirmed")).not.toBeInTheDocument();
  expect(screen.getByTestId("delegation-d2")).toHaveTextContent("live");
  expect(screen.getByTestId("delegation-accept-d3")).toBeEnabled();
  expect(screen.getByTestId("delegation-decline-d3")).toBeEnabled();
  expect(screen.getByTestId("delegation-withdraw-d4")).toBeEnabled();
  expect(screen.getByTestId("delegation-revoke-d5")).toBeEnabled();
  expect(api.post).toHaveBeenCalledTimes(1);
});

// The hold of 6 Dec, 09:40: a timeout (408) or a throttle (429) says nothing about access, so after an answer it keeps
// the list and its read-only Check again, like any failed read; a refusal still clears the card.
test.each([["times out (408)", 408], ["is throttled (429)", 429]])(
  "after a standalone answer, a list read that %s keeps the list, unconfirmed with its actions off, until a Check again succeeds; the answer is sent once", async (_name, status) => {
    const reads = queued(page([offer({ can_respond: true })]));
    api.post.mockResolvedValue({ data: {} });
    render(<DelegationCard />);
    fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
    await waitFor(() => expect(reads).toHaveLength(2));
    await act(async () => { reads[1].reject({ response: { status } }); });
    expect(screen.getByTestId("delegation-unconfirmed")).toHaveTextContent(UNCONFIRMED);
    expect(screen.getByTestId("delegation-d2")).toHaveTextContent("offered, not answered");
    expect(screen.getByTestId("delegation-accept-d2")).toBeDisabled();
    expect(screen.getByTestId("delegation-decline-d2")).toBeDisabled();
    fireEvent.click(screen.getByTestId("delegation-accept-d2"));
    fireEvent.click(screen.getByTestId("delegation-check-again"));
    await waitFor(() => expect(reads).toHaveLength(3));
    await act(async () => { reads[2].reject({ response: { status } }); });  // a Check again that fails the same way keeps it so
    expect(screen.getByTestId("delegation-unconfirmed")).toHaveTextContent(UNCONFIRMED);
    expect(screen.getByTestId("delegation-accept-d2")).toBeDisabled();
    fireEvent.click(screen.getByTestId("delegation-check-again"));
    await waitFor(() => expect(reads).toHaveLength(4));
    await act(async () => { reads[3].resolve(page([answered()])); });
    expect(screen.queryByTestId("delegation-unconfirmed")).not.toBeInTheDocument();
    expect(screen.getByTestId("delegation-d2")).toHaveTextContent("live");
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(mockAccessExecute).not.toHaveBeenCalled();
  });

test.each([["times out (408)", 408], ["is throttled (429)", 429]])(
  "an answer that %s, whose list read fails the same way, keeps the list with Check again; once a read shows the offer unanswered it can be answered again", async (_name, status) => {
    const reads = queued(page([offer({ can_respond: true })]));
    api.post.mockRejectedValueOnce({ response: { status, data: { detail: "Try again shortly" } } });
    render(<DelegationCard />);
    fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Try again shortly"));
    await waitFor(() => expect(reads).toHaveLength(2));
    await act(async () => { reads[1].reject({ response: { status } }); });
    expect(screen.getByTestId("delegation-unconfirmed")).toHaveTextContent(UNCONFIRMED);
    expect(screen.getByTestId("delegation-accept-d2")).toBeDisabled();
    expect(mockReviewSource).not.toHaveBeenCalled();  // a 4xx answer was not saved, so no record is fetched for review
    fireEvent.click(screen.getByTestId("delegation-check-again"));
    await waitFor(() => expect(reads).toHaveLength(3));
    await act(async () => { reads[2].resolve(page([offer({ can_respond: true })])); });
    expect(screen.queryByTestId("delegation-unconfirmed")).not.toBeInTheDocument();
    expect(screen.getByTestId("delegation-accept-d2")).toBeEnabled();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

test("in its offers-only form, a list read that is throttled (429) after an answer keeps the list with Check again", async () => {
  const reads = queued(page([offer({ can_respond: true })]));
  api.post.mockResolvedValue({ data: {} });
  render(<DelegationCard offersOnly />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(reads).toHaveLength(2));
  await act(async () => { reads[1].reject({ response: { status: 429 } }); });
  expect(screen.getByTestId("delegation-unconfirmed")).toHaveTextContent(UNCONFIRMED);
  expect(screen.getByTestId("delegation-accept-d2")).toBeDisabled();
  fireEvent.click(screen.getByTestId("delegation-check-again"));
  await waitFor(() => expect(reads).toHaveLength(3));
  await act(async () => { reads[2].resolve(page([answered()])); });
  expect(screen.queryByTestId("delegation-unconfirmed")).not.toBeInTheDocument();
  expect(screen.getByTestId("delegation-d2")).toHaveTextContent("live");
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("an answer whose response is lost and whose list read fails too keeps the card unconfirmed; a Check again that fails keeps it so", async () => {
  const reads = queued(page([offer({ can_respond: true })]));
  api.post.mockRejectedValue(new Error("Network Error"));
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Could not accept"));
  await waitFor(() => expect(reads).toHaveLength(2));
  await act(async () => { reads[1].reject(new Error("Network Error")); });
  expect(screen.getByTestId("delegation-unconfirmed")).toHaveTextContent(UNCONFIRMED);
  fireEvent.click(screen.getByTestId("delegation-check-again"));
  await waitFor(() => expect(reads).toHaveLength(3));
  await act(async () => { reads[2].reject({ response: { status: 502 } }); });
  expect(screen.getByTestId("delegation-unconfirmed")).toBeInTheDocument();
  expect(screen.getByTestId("delegation-accept-d2")).toBeDisabled();
  expect(api.post).toHaveBeenCalledTimes(1);
});

const CLEARING = { refused: { response: { status: 403 } }, context: new Error("This editor's context changed."), "signed out": { response: { status: 401 } },
  "throttled, context": { response: { status: 429 } }, "timed out, context": { response: { status: 408 } } };
test.each([["refused for access", "refused"], ["read after the context changed", "context"], ["refused as signed out (401)", "signed out"],
  ["throttled (429) after the context changed", "throttled, context"], ["timed out (408) after the context changed", "timed out, context"]])(
  "after an answer, a list read %s still clears the card", async (_name, failure) => {
    const reads = queued(page([offer({ can_respond: true })]));
    api.post.mockResolvedValue({ data: {} });
    render(<DelegationCard />);
    fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
    await waitFor(() => expect(reads).toHaveLength(2));
    if (failure.endsWith("context")) mockEditorState.current = false;
    await act(async () => { reads[1].reject(CLEARING[failure]); });
    expect(screen.queryByTestId("delegation-card")).not.toBeInTheDocument();
  });

test("a lock clears the card, unconfirmed or not, and a read still outstanding restores nothing", async () => {
  const reads = queued(page([offer({ can_respond: true })]));
  api.post.mockResolvedValue({ data: {} });
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(reads).toHaveLength(2));
  await act(async () => { reads[1].reject({ response: { status: 503 } }); });
  fireEvent.click(screen.getByTestId("delegation-check-again"));
  await waitFor(() => expect(reads).toHaveLength(3));
  await act(async () => { mockAccessForms.access_delegation.onLock(); });
  expect(screen.queryByTestId("delegation-card")).not.toBeInTheDocument();
  await act(async () => { reads[2].resolve(page([answered()])); });
  expect(screen.queryByTestId("delegation-card")).not.toBeInTheDocument();
});

test("with offers off, a list read that fails after a grant hides the card, as before", async () => {
  const reads = queued({ data: { can_delegate: true, active_for_me: [], delegable_capabilities: ["incident:resolve"], delegations: [] } });
  render(<DelegationCard />);
  fireEvent.change(await screen.findByTestId("delegation-to"), { target: { value: "g1" } });
  fireEvent.click(screen.getByTestId("delegation-cap-incident:resolve"));
  fireEvent.change(screen.getByTestId("delegation-until"), { target: { value: "2026-10-01T18:00" } });
  fireEvent.change(screen.getByTestId("delegation-reason"), { target: { value: "Show weekend" } });
  fireEvent.click(screen.getByTestId("delegation-submit"));
  await waitFor(() => expect(reads.length).toBeGreaterThan(1));
  await failAll(reads, 1);
  expect(reads).toHaveLength(3);  // both of the grant's reloads failed
  expect(screen.queryByTestId("delegation-card")).not.toBeInTheDocument();
  expect(screen.queryByTestId("delegation-unconfirmed")).not.toBeInTheDocument();
});

test.each([["times out (408)", 408], ["is throttled (429)", 429]])("with offers off, a list read that %s after a grant hides the card, as before", async (_name, status) => {
  const reads = queued({ data: { can_delegate: true, active_for_me: [], delegable_capabilities: ["incident:resolve"], delegations: [] } });
  render(<DelegationCard />);
  fireEvent.change(await screen.findByTestId("delegation-to"), { target: { value: "g1" } });
  fireEvent.click(screen.getByTestId("delegation-cap-incident:resolve"));
  fireEvent.change(screen.getByTestId("delegation-until"), { target: { value: "2026-10-01T18:00" } });
  fireEvent.change(screen.getByTestId("delegation-reason"), { target: { value: "Show weekend" } });
  fireEvent.click(screen.getByTestId("delegation-submit"));
  await waitFor(() => expect(reads.length).toBeGreaterThan(1));
  await failAll(reads, 1, status);
  expect(reads).toHaveLength(3);  // both of the grant's reloads failed
  expect(screen.queryByTestId("delegation-card")).not.toBeInTheDocument();
  expect(screen.queryByTestId("delegation-unconfirmed")).not.toBeInTheDocument();
});

test.each([["times out (408)", 408], ["is throttled (429)", 429]])("with offers on and no answer outstanding, a list read that %s after a grant hides the card, as before", async (_name, status) => {
  const reads = queued(page([], { can_delegate: true, delegable_capabilities: ["incident:resolve"] }));
  render(<DelegationCard />);
  fireEvent.change(await screen.findByTestId("delegation-to"), { target: { value: "g1" } });
  fireEvent.click(screen.getByTestId("delegation-cap-incident:resolve"));
  fireEvent.change(screen.getByTestId("delegation-until"), { target: { value: "2026-10-01T18:00" } });
  fireEvent.change(screen.getByTestId("delegation-reason"), { target: { value: "Show weekend" } });
  fireEvent.click(screen.getByTestId("delegation-submit"));
  await waitFor(() => expect(reads.length).toBeGreaterThan(1));
  await failAll(reads, 1, status);
  expect(reads).toHaveLength(3);  // both of the grant's reloads failed
  expect(screen.queryByTestId("delegation-card")).not.toBeInTheDocument();
});

test("a first read of the list that fails shows no card, as before", async () => {
  api.get.mockImplementation((url) => url === "/delegations" ? Promise.reject({ response: { status: 503 } }) : Promise.resolve({ data: [] }));
  render(<DelegationCard />);
  await waitFor(() => expect(listed()).toBe(1));
  await act(async () => {});
  expect(screen.queryByTestId("delegation-card")).not.toBeInTheDocument();
});

test("a withdrawal already open cannot be confirmed while the list is unconfirmed, until Check again confirms it", async () => {
  const withdrawable = offer({ id: "d4", from_name: "Gus", to_name: "Ada", can_withdraw: true });
  const reads = queued(page([offer({ id: "d3", can_respond: true }), withdrawable]));
  api.post.mockResolvedValue({ data: {} });
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-withdraw-d4"));
  fireEvent.change(screen.getByLabelText("Reason for withdrawing the offer"), { target: { value: "Found cover" } });
  fireEvent.click(screen.getByTestId("delegation-accept-d3"));  // an answer leaves an open withdrawal open
  await waitFor(() => expect(reads).toHaveLength(2));
  await act(async () => { reads[1].reject({ response: { status: 503 } }); });
  expect(screen.getByTestId("delegation-unconfirmed")).toBeInTheDocument();
  expect(screen.getByText("Confirm withdraw")).toBeDisabled();
  fireEvent.click(screen.getByText("Confirm withdraw"));
  expect(mockAccessExecute).not.toHaveBeenCalled();
  expect(api.post).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByTestId("delegation-check-again"));
  await waitFor(() => expect(reads).toHaveLength(3));
  await act(async () => { reads[2].resolve(page([answered("d3"), withdrawable])); });
  expect(screen.getByText("Confirm withdraw")).toBeEnabled();
  fireEvent.click(screen.getByText("Confirm withdraw"));  // and it works again
  await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledWith("revoke", expect.objectContaining({ delegation_id: "d4" })));
});

test("a decline already open cannot be confirmed while the list is unconfirmed after an answer whose response was lost", async () => {
  const reads = queued(page([offer({ can_respond: true }), offer({ id: "d3", can_respond: true })]));
  api.post.mockRejectedValue(new Error("Network Error"));  // a failed answer leaves an open decline open
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-decline-d2"));
  fireEvent.click(screen.getByTestId("delegation-accept-d3"));
  await waitFor(() => expect(reads).toHaveLength(2));
  await act(async () => { reads[1].reject(new Error("Network Error")); });
  expect(screen.getByTestId("delegation-unconfirmed")).toBeInTheDocument();
  expect(screen.getByTestId("delegation-decline-confirm-d2")).toBeDisabled();
  fireEvent.click(screen.getByTestId("delegation-decline-confirm-d2"));
  expect(api.post).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByTestId("delegation-check-again"));
  await waitFor(() => expect(reads).toHaveLength(3));
  await act(async () => { reads[2].resolve(page([offer({ can_respond: true }), answered("d3")])); });
  expect(screen.getByTestId("delegation-decline-confirm-d2")).toBeEnabled();
});

test("an offer made while the list is unconfirmed, whose reload fails too, keeps the card unconfirmed with its Check again", async () => {
  const reads = queued(page([offer({ can_respond: true })], { can_delegate: true, delegable_capabilities: ["incident:resolve"] }));
  api.post.mockResolvedValue({ data: {} });
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(reads).toHaveLength(2));
  await act(async () => { reads[1].reject({ response: { status: 503 } }); });
  expect(screen.getByTestId("delegation-unconfirmed")).toBeInTheDocument();
  fireEvent.change(screen.getByTestId("delegation-to"), { target: { value: "g1" } });
  fireEvent.click(screen.getByTestId("delegation-cap-incident:resolve"));
  fireEvent.change(screen.getByTestId("delegation-until"), { target: { value: "2026-10-01T18:00" } });
  fireEvent.change(screen.getByTestId("delegation-reason"), { target: { value: "Show weekend" } });
  fireEvent.click(screen.getByTestId("delegation-submit"));
  await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledWith("grant", expect.objectContaining({ to_user_id: "g1" })));
  await waitFor(() => expect(reads.length).toBeGreaterThan(2));
  await failAll(reads, 2);
  expect(screen.getByTestId("delegation-unconfirmed")).toBeInTheDocument();
  expect(screen.getByTestId("delegation-accept-d2")).toBeDisabled();
  const n = reads.length;
  fireEvent.click(screen.getByTestId("delegation-check-again"));
  await waitFor(() => expect(reads.length).toBe(n + 1));
  await act(async () => { reads[n].reject({ response: { status: 403 } }); });  // a refusal still clears it
  expect(screen.queryByTestId("delegation-card")).not.toBeInTheDocument();
});

test.each([
  ["an offer", "grant", () => {
    fireEvent.change(screen.getByTestId("delegation-to"), { target: { value: "g1" } });
    fireEvent.click(screen.getByTestId("delegation-cap-incident:resolve"));
    fireEvent.change(screen.getByTestId("delegation-until"), { target: { value: "2026-10-01T18:00" } });
    fireEvent.change(screen.getByTestId("delegation-reason"), { target: { value: "Show weekend" } });
    fireEvent.click(screen.getByTestId("delegation-submit"));
  }],
  ["a withdrawal", "revoke", () => {
    fireEvent.click(screen.getByTestId("delegation-withdraw-d4"));
    fireEvent.change(screen.getByLabelText("Reason for withdrawing the offer"), { target: { value: "Found cover" } });
    fireEvent.click(screen.getByText("Confirm withdraw"));
  }],
])("an answer whose list read is overtaken by %s's reload, which fails too, stays unconfirmed", async (_kind, action, start) => {
  const delegator = { can_delegate: true, delegable_capabilities: ["incident:resolve"] };
  const withdrawable = offer({ id: "d4", from_name: "Gus", to_name: "Ada", can_withdraw: true });
  const reads = queued(page([offer({ can_respond: true }), withdrawable], delegator));
  const command = settle(); mockAccessExecute.mockReturnValue(command.promise);
  api.post.mockResolvedValue({ data: {} });
  render(<DelegationCard />);
  await screen.findByTestId("delegation-accept-d2");
  start();
  await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledWith(action, expect.anything()));
  declineNow();  // answered while the command is still in flight
  await waitFor(() => expect(reads).toHaveLength(2));  // the answer's read of the list
  await act(async () => { command.resolve({ data: { ok: true } }); });
  await waitFor(() => expect(reads.length).toBeGreaterThan(2));  // the command's reload overtakes it
  await failAll(reads, 1);
  expect(screen.getByTestId("delegation-unconfirmed")).toHaveTextContent(UNCONFIRMED);
  expect(screen.getByTestId("delegation-accept-d2")).toBeDisabled();
  const n = reads.length;
  fireEvent.click(screen.getByTestId("delegation-check-again"));
  await waitFor(() => expect(reads).toHaveLength(n + 1));
  await act(async () => { reads[n].resolve(page([declined(), withdrawable], delegator)); });
  expect(screen.queryByTestId("delegation-unconfirmed")).not.toBeInTheDocument();
  expect(screen.getByTestId("delegation-d2")).toHaveTextContent("declined");
});

test.each([
  ["an offer", "grant", () => {
    fireEvent.change(screen.getByTestId("delegation-to"), { target: { value: "g1" } });
    fireEvent.click(screen.getByTestId("delegation-cap-incident:resolve"));
    fireEvent.change(screen.getByTestId("delegation-until"), { target: { value: "2026-10-01T18:00" } });
    fireEvent.change(screen.getByTestId("delegation-reason"), { target: { value: "Show weekend" } });
    fireEvent.click(screen.getByTestId("delegation-submit"));
  }],
  ["a withdrawal", "revoke", () => {
    fireEvent.click(screen.getByTestId("delegation-withdraw-d4"));
    fireEvent.change(screen.getByLabelText("Reason for withdrawing the offer"), { target: { value: "Found cover" } });
    fireEvent.click(screen.getByText("Confirm withdraw"));
  }],
])("an answer still being sent when %s's reload fails keeps the list, unconfirmed, until a read after it succeeds", async (_kind, action, start) => {
  const delegator = { can_delegate: true, delegable_capabilities: ["incident:resolve"] };
  const withdrawable = offer({ id: "d4", from_name: "Gus", to_name: "Ada", can_withdraw: true });
  const reads = queued(page([offer({ can_respond: true }), withdrawable], delegator));
  const command = settle(); mockAccessExecute.mockReturnValue(command.promise);
  const answer = settle(); api.post.mockReturnValue(answer.promise);
  render(<DelegationCard />);
  await screen.findByTestId("delegation-accept-d2");
  start();
  await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledWith(action, expect.anything()));
  declineNow();  // the answer is sent while the command is in flight
  await act(async () => { command.resolve({ data: { ok: true } }); });
  await waitFor(() => expect(reads.length).toBeGreaterThan(1));
  await failAll(reads, 1);  // the command's reload fails while the answer is still being sent
  expect(screen.getByTestId("delegation-unconfirmed")).toHaveTextContent(UNCONFIRMED);
  expect(screen.getByTestId("delegation-d2")).toHaveTextContent("offered, not answered");
  const n = reads.length;
  await act(async () => { answer.resolve({ data: {} }); });
  await waitFor(() => expect(reads).toHaveLength(n + 1));  // the answer's own read of the list
  await failAll(reads, n);
  expect(screen.getByTestId("delegation-unconfirmed")).toBeInTheDocument();
  expect(screen.getByTestId("delegation-accept-d2")).toBeDisabled();
  expect(api.post).toHaveBeenCalledTimes(1);
  const m = reads.length;
  fireEvent.click(screen.getByTestId("delegation-check-again"));
  await waitFor(() => expect(reads).toHaveLength(m + 1));
  await act(async () => { reads[m].resolve(page([declined(), withdrawable], delegator)); });
  expect(screen.queryByTestId("delegation-unconfirmed")).not.toBeInTheDocument();
  expect(screen.getByTestId("delegation-d2")).toHaveTextContent("declined");
});

test.each([["times out (408)", 408], ["is throttled (429)", 429]])(
  "an answer still being sent when a withdrawal's reload %s keeps the list, unconfirmed, until a read after it succeeds", async (_name, status) => {
    const delegator = { can_delegate: true, delegable_capabilities: ["incident:resolve"] };
    const withdrawable = offer({ id: "d4", from_name: "Gus", to_name: "Ada", can_withdraw: true });
    const reads = queued(page([offer({ can_respond: true }), withdrawable], delegator));
    const command = settle(); mockAccessExecute.mockReturnValue(command.promise);
    const answer = settle(); api.post.mockReturnValue(answer.promise);
    render(<DelegationCard />);
    await screen.findByTestId("delegation-accept-d2");
    fireEvent.click(screen.getByTestId("delegation-withdraw-d4"));
    fireEvent.change(screen.getByLabelText("Reason for withdrawing the offer"), { target: { value: "Found cover" } });
    fireEvent.click(screen.getByText("Confirm withdraw"));
    await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledWith("revoke", expect.anything()));
    declineNow();  // the answer is sent while the withdrawal is in flight
    await act(async () => { command.resolve({ data: { ok: true } }); });
    await waitFor(() => expect(reads.length).toBeGreaterThan(1));
    await failAll(reads, 1, status);  // the withdrawal's reload, while the answer is still being sent
    expect(screen.getByTestId("delegation-unconfirmed")).toHaveTextContent(UNCONFIRMED);
    expect(screen.getByTestId("delegation-accept-d2")).toBeDisabled();
    const n = reads.length;
    await act(async () => { answer.resolve({ data: {} }); });
    await waitFor(() => expect(reads).toHaveLength(n + 1));  // the answer's own read of the list
    await failAll(reads, n, status);
    expect(screen.getByTestId("delegation-unconfirmed")).toBeInTheDocument();
    expect(screen.getByTestId("delegation-accept-d2")).toBeDisabled();
    expect(api.post).toHaveBeenCalledTimes(1);
    const m = reads.length;
    fireEvent.click(screen.getByTestId("delegation-check-again"));
    await waitFor(() => expect(reads).toHaveLength(m + 1));
    await act(async () => { reads[m].resolve(page([declined()], delegator)); });
    expect(screen.queryByTestId("delegation-unconfirmed")).not.toBeInTheDocument();
    expect(screen.getByTestId("delegation-d2")).toHaveTextContent("declined");
  });

test("an offer already answered cannot be answered again while the list is read after it; another offer can", async () => {
  const reads = queued(page([offer({ can_respond: true }), offer({ id: "d3", can_respond: true })]));
  api.post.mockResolvedValue({ data: {} });
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(reads).toHaveLength(2));
  await waitFor(() => expect(screen.getByTestId("delegation-accept-d3")).toBeEnabled());  // the answer is back
  expect(screen.getByTestId("delegation-accept-d2")).toBeDisabled();
  expect(screen.getByTestId("delegation-decline-d2")).toBeDisabled();
  expect(screen.queryByTestId("delegation-unconfirmed")).not.toBeInTheDocument();
  await act(async () => { reads[1].resolve(page([answered("d2"), offer({ id: "d3", can_respond: true })])); });
  expect(screen.queryByTestId("delegation-accept-d2")).not.toBeInTheDocument();
  expect(screen.getByTestId("delegation-accept-d3")).toBeEnabled();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("an offer whose answer the server refused can be answered again once the list is read", async () => {
  const reads = queued(page([offer({ can_respond: true })]));
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "This offer can no longer be accepted" } } });
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("This offer can no longer be accepted"));
  await waitFor(() => expect(reads).toHaveLength(2));
  await act(async () => { reads[1].resolve(page([offer({ can_respond: true })])); });
  expect(screen.getByTestId("delegation-accept-d2")).toBeEnabled();
  expect(screen.getByTestId("delegation-decline-d2")).toBeEnabled();
});

test("a click that lands after a list read failed, before the card has rendered it, sends nothing", async () => {
  const withdrawable = offer({ id: "d4", from_name: "Gus", to_name: "Ada", can_withdraw: true });
  const reads = queued(page([offer({ can_respond: true }), offer({ id: "d3", can_respond: true }), withdrawable]));
  api.post.mockResolvedValue({ data: {} });
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-withdraw-d4"));
  fireEvent.change(screen.getByLabelText("Reason for withdrawing the offer"), { target: { value: "Found cover" } });
  fireEvent.click(screen.getByTestId("delegation-accept-d2"));
  await waitFor(() => expect(reads).toHaveLength(2));
  await waitFor(() => expect(screen.getByTestId("delegation-accept-d3")).toBeEnabled());
  // Outside act on purpose: the failure is handled and its render is still to come, which is the moment under test.
  // React warns that the update was not wrapped in act; only that warning is kept out of the output.
  const error = console.error;
  const quiet = jest.spyOn(console, "error").mockImplementation((msg, ...rest) => { if (!String(msg).includes("not wrapped in act")) error(msg, ...rest); });
  try {
    reads[1].reject({ response: { status: 503 } });
    for (let i = 0; i < 5; i += 1) await Promise.resolve();
    fireEvent.click(screen.getByTestId("delegation-accept-d3"));
    fireEvent.click(screen.getByText("Confirm withdraw"));
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(mockAccessExecute).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.getByTestId("delegation-unconfirmed")).toBeInTheDocument());
  } finally { quiet.mockRestore(); }
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("an answer still being sent when the list is read successfully stays unconfirmed until a read after it succeeds", async () => {
  const delegator = { can_delegate: true, delegable_capabilities: ["incident:resolve"] };
  const reads = queued(page([offer({ can_respond: true })], delegator));
  const command = settle(); mockAccessExecute.mockReturnValue(command.promise);
  const answer = settle(); api.post.mockReturnValue(answer.promise);
  render(<DelegationCard />);
  await screen.findByTestId("delegation-accept-d2");
  fireEvent.change(screen.getByTestId("delegation-to"), { target: { value: "g1" } });
  fireEvent.click(screen.getByTestId("delegation-cap-incident:resolve"));
  fireEvent.change(screen.getByTestId("delegation-until"), { target: { value: "2026-10-01T18:00" } });
  fireEvent.change(screen.getByTestId("delegation-reason"), { target: { value: "Show weekend" } });
  fireEvent.click(screen.getByTestId("delegation-submit"));
  await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledWith("grant", expect.anything()));
  declineNow();
  await act(async () => { command.resolve({ data: { ok: true } }); });
  await waitFor(() => expect(reads.length).toBeGreaterThan(1));
  await succeedAll(reads, 1, page([offer({ can_respond: true })], delegator));  // read before the answer is back
  expect(screen.getByTestId("delegation-accept-d2")).toBeDisabled();
  const n = reads.length;
  await act(async () => { answer.resolve({ data: {} }); });
  await waitFor(() => expect(reads).toHaveLength(n + 1));
  await failAll(reads, n);  // the answer's own read fails: the answer is still unconfirmed
  expect(screen.getByTestId("delegation-unconfirmed")).toHaveTextContent(UNCONFIRMED);
  expect(screen.getByTestId("delegation-accept-d2")).toBeDisabled();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a read that succeeds while an answer is still being sent does not confirm it: a later read that fails keeps the list, unconfirmed", async () => {
  const delegator = { can_delegate: true, delegable_capabilities: ["incident:resolve"] };
  const reads = queued(page([offer({ can_respond: true })], delegator));
  const command = settle(); mockAccessExecute.mockReturnValue(command.promise);
  const answer = settle(); api.post.mockReturnValue(answer.promise);
  render(<DelegationCard />);
  await screen.findByTestId("delegation-accept-d2");
  fireEvent.change(screen.getByTestId("delegation-to"), { target: { value: "g1" } });
  fireEvent.click(screen.getByTestId("delegation-cap-incident:resolve"));
  fireEvent.change(screen.getByTestId("delegation-until"), { target: { value: "2026-10-01T18:00" } });
  fireEvent.change(screen.getByTestId("delegation-reason"), { target: { value: "Show weekend" } });
  fireEvent.click(screen.getByTestId("delegation-submit"));
  await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledWith("grant", expect.anything()));
  declineNow();  // the answer is on its way
  await act(async () => { command.resolve({ data: { ok: true } }); });
  await waitFor(() => expect(reads).toHaveLength(2));
  await act(async () => { reads[1].resolve(page([offer({ can_respond: true })], delegator)); });  // the grant's first reload succeeds
  await waitFor(() => expect(reads).toHaveLength(3));
  await act(async () => { reads[2].reject({ response: { status: 503 } }); });  // its second fails, the answer still not back
  expect(screen.getByTestId("delegation-unconfirmed")).toHaveTextContent(UNCONFIRMED);
  expect(screen.getByTestId("delegation-d2")).toHaveTextContent("offered, not answered");
  await act(async () => { answer.resolve({ data: {} }); });
  await waitFor(() => expect(reads).toHaveLength(4));
  await act(async () => { reads[3].resolve(page([declined()], delegator)); });
  expect(screen.queryByTestId("delegation-unconfirmed")).not.toBeInTheDocument();
  expect(screen.getByTestId("delegation-d2")).toHaveTextContent("declined");
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("an answer still being sent when the card is cleared by a refused read cannot be sent again once the card is back", async () => {
  const delegator = { can_delegate: true, delegable_capabilities: ["incident:resolve"] };
  const reads = queued(page([offer({ can_respond: true })], delegator));
  const command = settle(); mockAccessExecute.mockReturnValue(command.promise);
  const answer = settle(); api.post.mockReturnValue(answer.promise);
  render(<DelegationCard />);
  await screen.findByTestId("delegation-accept-d2");
  fireEvent.change(screen.getByTestId("delegation-to"), { target: { value: "g1" } });
  fireEvent.click(screen.getByTestId("delegation-cap-incident:resolve"));
  fireEvent.change(screen.getByTestId("delegation-until"), { target: { value: "2026-10-01T18:00" } });
  fireEvent.change(screen.getByTestId("delegation-reason"), { target: { value: "Show weekend" } });
  fireEvent.click(screen.getByTestId("delegation-submit"));
  await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledWith("grant", expect.anything()));
  declineNow();  // the answer is on its way
  await act(async () => { command.resolve({ data: { ok: true } }); });
  await waitFor(() => expect(reads).toHaveLength(2));
  await act(async () => { reads[1].reject({ response: { status: 403 } }); });  // the grant's first reload is refused for access
  expect(screen.queryByTestId("delegation-card")).not.toBeInTheDocument();
  await waitFor(() => expect(reads).toHaveLength(3));
  await act(async () => { reads[2].resolve(page([offer({ can_respond: true })], delegator)); });  // its second, before the answer is back
  await act(async () => { answer.resolve({ data: {} }); });
  await waitFor(() => expect(reads).toHaveLength(4));  // the answer's own read, still outstanding
  expect(screen.getByTestId("delegation-accept-d2")).toBeDisabled();
  expect(screen.getByTestId("delegation-decline-d2")).toBeDisabled();
  await act(async () => { reads[3].resolve(page([declined()], delegator)); });
  expect(screen.getByTestId("delegation-d2")).toHaveTextContent("declined");
  expect(api.post).toHaveBeenCalledTimes(1);
});

test.each([["times out (408)", 408], ["is throttled (429)", 429]])(
  "an answer still being sent when a grant's reload %s keeps the list, unconfirmed, and is never sent again", async (_name, status) => {
    const delegator = { can_delegate: true, delegable_capabilities: ["incident:resolve"] };
    const reads = queued(page([offer({ can_respond: true })], delegator));
    const command = settle(); mockAccessExecute.mockReturnValue(command.promise);
    const answer = settle(); api.post.mockReturnValue(answer.promise);
    render(<DelegationCard />);
    await screen.findByTestId("delegation-accept-d2");
    fireEvent.change(screen.getByTestId("delegation-to"), { target: { value: "g1" } });
    fireEvent.click(screen.getByTestId("delegation-cap-incident:resolve"));
    fireEvent.change(screen.getByTestId("delegation-until"), { target: { value: "2026-10-01T18:00" } });
    fireEvent.change(screen.getByTestId("delegation-reason"), { target: { value: "Show weekend" } });
    fireEvent.click(screen.getByTestId("delegation-submit"));
    await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledWith("grant", expect.anything()));
    declineNow();  // the answer is on its way
    await act(async () => { command.resolve({ data: { ok: true } }); });
    await waitFor(() => expect(reads).toHaveLength(2));
    await act(async () => { reads[1].reject({ response: { status } }); });  // the grant's first reload
    expect(screen.getByTestId("delegation-unconfirmed")).toHaveTextContent(UNCONFIRMED);
    expect(screen.getByTestId("delegation-accept-d2")).toBeDisabled();
    expect(screen.getByTestId("delegation-check-again")).toBeInTheDocument();
    await waitFor(() => expect(reads).toHaveLength(3));
    await act(async () => { reads[2].resolve(page([offer({ can_respond: true })], delegator)); });  // its second, before the answer is back
    await act(async () => { answer.resolve({ data: {} }); });
    await waitFor(() => expect(reads).toHaveLength(4));  // the answer's own read, still outstanding
    expect(screen.getByTestId("delegation-accept-d2")).toBeDisabled();
    expect(screen.getByTestId("delegation-decline-d2")).toBeDisabled();
    await act(async () => { reads[3].resolve(page([declined()], delegator)); });
    expect(screen.queryByTestId("delegation-unconfirmed")).not.toBeInTheDocument();
    expect(screen.getByTestId("delegation-d2")).toHaveTextContent("declined");
    expect(api.post).toHaveBeenCalledTimes(1);
  });

test("an offer whose answer was refused can be answered again once a read after it succeeds, while another answer is on its way", async () => {
  const reads = queued(page([offer({ can_respond: true }), offer({ id: "d3", can_respond: true })]));
  const second = settle();
  api.post.mockRejectedValueOnce({ response: { status: 503 } }).mockReturnValueOnce(second.promise);
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));  // not saved
  await waitFor(() => expect(reads).toHaveLength(2));
  await waitFor(() => expect(screen.getByTestId("delegation-accept-d3")).toBeEnabled());
  fireEvent.click(screen.getByTestId("delegation-accept-d3"));  // on its way
  await act(async () => { reads[1].resolve(page([offer({ can_respond: true }), offer({ id: "d3", can_respond: true })])); });
  await act(async () => { second.resolve({ data: {} }); });
  await waitFor(() => expect(reads).toHaveLength(3));  // d3's own read, still outstanding
  expect(screen.getByTestId("delegation-accept-d2")).toBeEnabled();  // the read after d2's answer showed it
  expect(screen.getByTestId("delegation-accept-d3")).toBeDisabled();
  await act(async () => { reads[2].resolve(page([offer({ can_respond: true }), answered("d3")])); });
  expect(screen.getByTestId("delegation-accept-d2")).toBeEnabled();
  expect(screen.getByTestId("delegation-d3")).toHaveTextContent("live");
  expect(api.post).toHaveBeenCalledTimes(2);
  api.post.mockResolvedValueOnce({ data: {} });
  fireEvent.click(screen.getByTestId("delegation-accept-d2"));  // answered again, once
  await waitFor(() => expect(reads).toHaveLength(4));
  expect(api.post.mock.calls.map(([url]) => url)).toEqual(["/delegations/d2/respond", "/delegations/d3/respond", "/delegations/d2/respond"]);
  await act(async () => { reads[3].resolve(page([answered(), answered("d3")])); });
  expect(screen.getByTestId("delegation-d2")).toHaveTextContent("live");
});

test("an offer whose decline was refused can be declined again once a read after it succeeds, while another answer is on its way", async () => {
  const reads = queued(page([offer({ can_respond: true }), offer({ id: "d3", can_respond: true })]));
  const second = settle();
  api.post.mockRejectedValueOnce({ response: { status: 503 } }).mockReturnValueOnce(second.promise).mockResolvedValueOnce({ data: {} });
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-decline-d2"));
  fireEvent.click(screen.getByTestId("delegation-decline-confirm-d2"));  // not saved
  await waitFor(() => expect(reads).toHaveLength(2));
  await waitFor(() => expect(screen.getByTestId("delegation-accept-d3")).toBeEnabled());
  fireEvent.click(screen.getByTestId("delegation-accept-d3"));  // on its way
  await act(async () => { reads[1].resolve(page([offer({ can_respond: true }), offer({ id: "d3", can_respond: true })])); });
  await act(async () => { second.resolve({ data: {} }); });  // d3's answer closes the decline left open on d2
  await waitFor(() => expect(reads).toHaveLength(3));  // d3's own read, still outstanding
  expect(screen.getByTestId("delegation-decline-d2")).toBeEnabled();  // the read after d2's decline showed it
  fireEvent.click(screen.getByTestId("delegation-decline-d2"));
  fireEvent.change(screen.getByLabelText("Reason for declining (optional)"), { target: { value: "Away that week" } });
  fireEvent.click(screen.getByTestId("delegation-decline-confirm-d2"));  // declined again, once
  await waitFor(() => expect(reads).toHaveLength(4));
  expect(api.post.mock.calls.map(([url, body]) => [url, body.decision])).toEqual([
    ["/delegations/d2/respond", "decline"], ["/delegations/d3/respond", "accept"], ["/delegations/d2/respond", "decline"]]);
  expect(api.post.mock.calls[2][1]).toEqual({ decision: "decline", reason: "Away that week" });
});

test("an offer a read showed unanswered is turned off with the rest when a later answer's read fails, until Check again", async () => {
  const reads = queued(page([offer({ can_respond: true }), offer({ id: "d3", can_respond: true })]));
  api.post.mockRejectedValueOnce({ response: { status: 503 } }).mockRejectedValueOnce(new Error("Network Error"));  // d2 refused; d3's response lost
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(reads).toHaveLength(2));
  await act(async () => { reads[1].resolve(page([offer({ can_respond: true }), offer({ id: "d3", can_respond: true })])); });
  expect(screen.getByTestId("delegation-accept-d2")).toBeEnabled();  // the read after d2's answer showed it unanswered
  fireEvent.click(screen.getByTestId("delegation-decline-d2"));  // a decline opened on d2
  fireEvent.click(screen.getByTestId("delegation-accept-d3"));
  await waitFor(() => expect(reads).toHaveLength(3));
  await act(async () => { reads[2].reject({ response: { status: 503 } }); });
  expect(screen.getByTestId("delegation-unconfirmed")).toHaveTextContent(UNCONFIRMED);
  for (const id of ["delegation-accept-d2", "delegation-decline-confirm-d2", "delegation-accept-d3", "delegation-decline-d3"]) expect(screen.getByTestId(id)).toBeDisabled();
  fireEvent.click(screen.getByTestId("delegation-check-again"));
  await waitFor(() => expect(reads).toHaveLength(4));
  await act(async () => { reads[3].resolve(page([offer({ can_respond: true }), answered("d3")])); });
  expect(screen.queryByTestId("delegation-unconfirmed")).not.toBeInTheDocument();
  expect(screen.getByTestId("delegation-accept-d2")).toBeEnabled();
  expect(screen.getByTestId("delegation-decline-confirm-d2")).toBeEnabled();
  expect(screen.getByTestId("delegation-d3")).toHaveTextContent("live");
  expect(api.post).toHaveBeenCalledTimes(2);
});

test("two answers clicked before the card renders send only the first", async () => {
  queued(page([offer({ can_respond: true }), offer({ id: "d3", can_respond: true })]));
  const answer = settle(); api.post.mockReturnValue(answer.promise);
  render(<DelegationCard />);
  const first = await screen.findByTestId("delegation-accept-d2"); const second = screen.getByTestId("delegation-accept-d3");
  act(() => { first.click(); second.click(); });  // both handled before React renders the first
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post.mock.calls[0][0]).toBe("/delegations/d2/respond");
  await act(async () => { answer.resolve({ data: {} }); });
});

test("once Check again confirms the list, an offer whose reload fails hides the card, as before", async () => {
  const delegator = { can_delegate: true, delegable_capabilities: ["incident:resolve"] };
  const reads = queued(page([offer({ can_respond: true })], delegator));
  api.post.mockResolvedValue({ data: {} });
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(reads).toHaveLength(2));
  await act(async () => { reads[1].reject({ response: { status: 503 } }); });
  expect(screen.getByTestId("delegation-unconfirmed")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("delegation-check-again"));
  await waitFor(() => expect(reads).toHaveLength(3));
  await act(async () => { reads[2].resolve(page([answered()], delegator)); });
  expect(screen.queryByTestId("delegation-unconfirmed")).not.toBeInTheDocument();
  fireEvent.change(screen.getByTestId("delegation-to"), { target: { value: "g1" } });
  fireEvent.click(screen.getByTestId("delegation-cap-incident:resolve"));
  fireEvent.change(screen.getByTestId("delegation-until"), { target: { value: "2026-10-01T18:00" } });
  fireEvent.change(screen.getByTestId("delegation-reason"), { target: { value: "Show weekend" } });
  fireEvent.click(screen.getByTestId("delegation-submit"));
  await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledWith("grant", expect.objectContaining({ to_user_id: "g1" })));
  await waitFor(() => expect(reads.length).toBeGreaterThan(3));
  await failAll(reads, 3);
  expect(screen.queryByTestId("delegation-card")).not.toBeInTheDocument();
});

// Limit 13 of #1778: the server applies an accepted capability at once, but screens gated on the signed-in user's
// delegated_capabilities (lib/permissions.js can()) read it from /auth/me. Once an accept is saved, or may have been,
// the card has the signed-in user read again; nothing else it does changes what that user holds.
const refreshMe = () => mockAuth.current.refreshMe;

test("once an accept is saved, the signed-in user is read again, once, so what it hands over shows at once", async () => {
  listing({ acceptance_required: true, delegations: [offer({ can_respond: true })] });
  const post = deferred(); api.post.mockReturnValue(post.promise);
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/delegations/d2/respond", { decision: "accept" }, mockScope));
  await act(async () => {});
  expect(refreshMe()).not.toHaveBeenCalled();  // not before the answer is saved
  await act(async () => { post.resolve({ data: { id: "d2", status: "active" } }); });
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Accepted"));
  expect(refreshMe()).toHaveBeenCalledTimes(1);
  expect(refreshMe()).toHaveBeenCalledWith();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("in its offers-only form, an accept that is saved reads the signed-in user again", async () => {
  listing({ acceptance_required: true, delegations: [offer({ can_respond: true })] });
  api.post.mockResolvedValue({ data: { id: "d2", status: "active" } });
  render(<DelegationCard offersOnly />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Accepted"));
  expect(refreshMe()).toHaveBeenCalledTimes(1);
});

test.each([["its response is lost", () => new Error("Network Error")], ["the server fails (503)", () => ({ response: { status: 503 } })]])(
  "an accept that may have been saved, as when %s, reads the signed-in user again, once", async (_name, failure) => {
    listing({ acceptance_required: true, delegations: [offer({ can_respond: true })] });
    api.post.mockRejectedValue(failure());
    render(<DelegationCard />);
    fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Could not accept"));
    expect(refreshMe()).toHaveBeenCalledTimes(1);
    expect(api.post).toHaveBeenCalledTimes(1);
  });

test.each([[403], [404], [422], [408], [429]])("an accept the server answers %s, which saved nothing, leaves the signed-in user unread", async (status) => {
  listing({ acceptance_required: true, delegations: [offer({ can_respond: true })] });
  api.post.mockRejectedValue({ response: { status, data: { detail: "This offer can no longer be accepted" } } });
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("This offer can no longer be accepted"));
  await act(async () => {});
  expect(refreshMe()).not.toHaveBeenCalled();
});

// The independent review of this change: an offer already answered on another tab or device is refused here with 409
// ("not awaiting an answer"), and the list read after it shows the capability held, so the signed-in user is read too.
test("an accept answered 409, as when the offer was already accepted on another tab or device, reads the signed-in user again, once", async () => {
  listing({ acceptance_required: true, delegations: [offer({ can_respond: true })] });
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "This delegation is not awaiting an answer" } } });
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("This delegation is not awaiting an answer"));
  await act(async () => {});
  expect(refreshMe()).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledTimes(1);
});

// Its re-check: the respond route answers 409 for two more reasons, and the card cannot tell them apart from the status,
// so it reads the signed-in user then too: one read more than needed, kept only for the same account.
test.each([["This offer has lapsed"], ["This offer can no longer be accepted"]])(
  "an accept answered 409 \"%s\" also reads the signed-in user again, once, as any 409 does", async (detail) => {
    listing({ acceptance_required: true, delegations: [offer({ can_respond: true })] });
    api.post.mockRejectedValue({ response: { status: 409, data: { detail } } });
    render(<DelegationCard />);
    fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(detail));
    await act(async () => {});
    expect(refreshMe()).toHaveBeenCalledTimes(1);
  });

test("a decline answered 409 leaves the signed-in user unread", async () => {
  listing({ acceptance_required: true, delegations: [offer({ can_respond: true })] });
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "This delegation is not awaiting an answer" } } });
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-decline-d2"));
  fireEvent.click(screen.getByTestId("delegation-decline-confirm-d2"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("This delegation is not awaiting an answer"));
  await act(async () => {});
  expect(refreshMe()).not.toHaveBeenCalled();
});

test.each([["saved", () => Promise.resolve({ data: { id: "d2", status: "declined" } })], ["lost", () => Promise.reject(new Error("Network Error"))]])(
  "a decline, %s, leaves the signed-in user unread: it hands nothing over", async (_name, answer) => {
    listing({ acceptance_required: true, delegations: [offer({ can_respond: true })] });
    api.post.mockImplementation(answer);
    render(<DelegationCard />);
    fireEvent.click(await screen.findByTestId("delegation-decline-d2"));
    fireEvent.click(screen.getByTestId("delegation-decline-confirm-d2"));
    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/delegations/d2/respond", { decision: "decline" }, mockScope));
    await waitFor(() => expect(toast.success.mock.calls.length + toast.error.mock.calls.length).toBe(1));
    await act(async () => {});
    expect(refreshMe()).not.toHaveBeenCalled();
  });

test("with offers on, an offer made or withdrawn by the delegator leaves the signed-in user unread", async () => {
  listing({ acceptance_required: true, can_delegate: true, delegable_capabilities: ["incident:resolve"], delegations: [offer({ can_withdraw: true })] });
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-withdraw-d2"));
  fireEvent.change(screen.getByLabelText("Reason for withdrawing the offer"), { target: { value: "Found cover" } });
  fireEvent.click(screen.getByText("Confirm withdraw"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Withdrawn"));
  fireEvent.change(screen.getByTestId("delegation-to"), { target: { value: "g1" } });
  fireEvent.click(screen.getByTestId("delegation-cap-incident:resolve"));
  fireEvent.change(screen.getByTestId("delegation-until"), { target: { value: "2026-12-01T18:00" } });
  fireEvent.change(screen.getByTestId("delegation-reason"), { target: { value: "Show weekend" } });
  fireEvent.click(screen.getByTestId("delegation-submit"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Offered; it applies once they accept it"));
  await act(async () => {});
  expect(refreshMe()).not.toHaveBeenCalled();
});

test("with offers off, the card is as it was: a grant, a revoke and a leftover offer's withdrawal leave the signed-in user unread", async () => {
  listing({ can_delegate: true, delegable_capabilities: ["incident:resolve"], delegations: [
    { id: "d1", from_name: "Ada", to_name: "Gus", capabilities: ["training:write"], starts_at: "2026-09-20", ends_at: "2026-09-27", reason: "Cover", status: "active", live: true },
    offer({ can_withdraw: true, lapsed: undefined })] });
  render(<DelegationCard />);
  expect(await screen.findByText(INTRO_OFF)).toBeInTheDocument();
  expect(screen.queryByTestId("delegation-accept-d2")).not.toBeInTheDocument();
  fireEvent.change(screen.getByTestId("delegation-to"), { target: { value: "g1" } });
  fireEvent.click(screen.getByTestId("delegation-cap-incident:resolve"));
  fireEvent.change(screen.getByTestId("delegation-until"), { target: { value: "2026-10-01T18:00" } });
  fireEvent.change(screen.getByTestId("delegation-reason"), { target: { value: "Show weekend" } });
  fireEvent.click(screen.getByTestId("delegation-submit"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Delegated; it applies on their next request"));
  fireEvent.click(screen.getByTestId("delegation-revoke-d1"));
  fireEvent.change(screen.getByLabelText("Reason for revoking delegation"), { target: { value: "Back early" } });
  fireEvent.click(screen.getByText("Confirm revoke"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Revoked"));
  fireEvent.click(screen.getByTestId("delegation-withdraw-d2"));
  fireEvent.change(screen.getByLabelText("Reason for withdrawing the offer"), { target: { value: "Found cover" } });
  fireEvent.click(screen.getByText("Confirm withdraw"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Withdrawn"));
  await act(async () => {});
  expect(mockAccessExecute.mock.calls.map(([action]) => action)).toEqual(["grant", "revoke", "revoke"]);
  expect(api.post).not.toHaveBeenCalled();
  expect(refreshMe()).not.toHaveBeenCalled();
});

test("a read of the signed-in user that fails changes nothing on the card, and the answer is not sent again", async () => {
  listing({ acceptance_required: true, delegations: [offer({ can_respond: true })] });
  api.post.mockResolvedValue({ data: { id: "d2", status: "active" } });
  mockAuth.current.refreshMe.mockRejectedValue(new Error("Network Error"));
  const before = listed();
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Accepted"));
  await waitFor(() => expect(listed()).toBeGreaterThan(before + 1));
  await act(async () => {});
  expect(refreshMe()).toHaveBeenCalledTimes(1);
  expect(toast.error).not.toHaveBeenCalled();
  expect(screen.getByTestId("delegation-card")).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("where no signed-in user is provided, an accept is still sent and saved, and nothing is read", async () => {
  mockAuth.current = null;
  listing({ acceptance_required: true, delegations: [offer({ can_respond: true })] });
  api.post.mockResolvedValue({ data: { id: "d2", status: "active" } });
  const before = listed();
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Accepted"));
  await waitFor(() => expect(listed()).toBeGreaterThan(before + 1));  // the list is read again after the answer
  await act(async () => {});
  expect(toast.error).not.toHaveBeenCalled();  // the saved accept is not reported as failed (the independent review)
  expect(api.post).toHaveBeenCalledTimes(1);
});

// A read of the signed-in user moves the session's identity version, and the API client refuses the response to any
// request sent before it moved. So the card's own reads after an accept (the list, and the record when the answer may
// have been saved) are asked for only once that read is done, and until then no other offer can be answered: two
// reads of the signed-in user never overlap, so a second accept is not lost to the first.
test.each([
  ["is saved", () => Promise.resolve({ data: { id: "d2", status: "active" } }), true],
  ["is lost", () => Promise.reject(new Error("Network Error")), true],
  ["fails (503)", () => Promise.reject({ response: { status: 503 } }), true],
  ["is answered 409", () => Promise.reject({ response: { status: 409, data: { detail: "This delegation is not awaiting an answer" } } }), false],
])("an accept that %s: the list is read again only once the signed-in user's read is done, and nothing else can be answered meanwhile", async (_name, answer, reviews) => {
  listing({ acceptance_required: true, delegations: [offer({ can_respond: true }), offer({ id: "d3", can_respond: true })] });
  const me = deferred(); mockAuth.current.refreshMe.mockReturnValue(me.promise);
  api.post.mockImplementation(answer);
  render(<DelegationCard />);
  const accept = await screen.findByTestId("delegation-accept-d2");
  const before = listed();
  fireEvent.click(accept);
  await waitFor(() => expect(refreshMe()).toHaveBeenCalledTimes(1));
  await act(async () => {});
  expect(listed()).toBe(before);  // the list is not read again before, or while, the signed-in user is read
  expect(mockReviewSource).not.toHaveBeenCalled();
  expect(screen.getByTestId("delegation-accept-d3")).toBeDisabled();
  expect(screen.getByTestId("delegation-decline-d3")).toBeDisabled();
  fireEvent.click(screen.getByTestId("delegation-accept-d3"));
  await act(async () => { me.resolve(null); });
  await waitFor(() => expect(listed()).toBe(before + 1));
  expect(mockReviewSource).toHaveBeenCalledTimes(reviews ? 1 : 0);
  await waitFor(() => expect(screen.getByTestId("delegation-accept-d3")).not.toBeDisabled());
  expect(api.post).toHaveBeenCalledTimes(1);  // the click on d3 while the user was read sent nothing
  expect(refreshMe()).toHaveBeenCalledTimes(1);
});

// The independent review of that order: the API client has no timeout, so a read of the signed-in user that never
// answers would leave the answer in progress, the list unread and every answer off. The card waits for it five seconds
// at most, then reads the list anyway.
test.each([
  ["is saved", () => Promise.resolve({ data: { id: "d2", status: "active" } })],
  ["is lost", () => Promise.reject(new Error("Network Error"))],
  ["is answered 409", () => Promise.reject({ response: { status: 409, data: { detail: "This delegation is not awaiting an answer" } } })],
])("an accept that %s, whose read of the signed-in user never answers: after five seconds the list is read again anyway, and answers come back on", async (_name, answer) => {
  jest.useFakeTimers();
  try {
    listing({ acceptance_required: true, delegations: [offer({ can_respond: true }), offer({ id: "d3", can_respond: true })] });
    mockAuth.current.refreshMe.mockReturnValue(new Promise(() => {}));  // never answers
    api.post.mockImplementation(answer);
    render(<DelegationCard />);
    const accept = await screen.findByTestId("delegation-accept-d2");
    const before = listed();
    fireEvent.click(accept);
    await waitFor(() => expect(refreshMe()).toHaveBeenCalledTimes(1));
    await act(async () => { jest.advanceTimersByTime(4000); });
    expect(listed()).toBe(before);  // still waiting for the signed-in user's read
    expect(screen.getByTestId("delegation-accept-d3")).toBeDisabled();
    await act(async () => { jest.advanceTimersByTime(1000); });
    await waitFor(() => expect(listed()).toBe(before + 1));
    await waitFor(() => expect(screen.getByTestId("delegation-accept-d3")).not.toBeDisabled());
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(refreshMe()).toHaveBeenCalledTimes(1);
  } finally { jest.useRealTimers(); }
});

// The lead's B04 on #1870 (known limit 3): a read of the signed-in user that answers after those five seconds, with a
// second accept sent meanwhile. refreshMe keeps nothing read under an identity version that has since moved, so when
// the first read landed first, the second accept's read was dropped, and its capability did not reach the gated
// screens until some later read. Now, once the newest read is applied, the accepts go on at once (an older read landing
// after it is dropped); otherwise, when a read was started while another was out, the card reads the signed-in user
// once more when all of them are done, alone, so no read it had out can drop it. An accept reads the list only after
// that, still five seconds at most after its own read began.
const twoOffers = () => listing({ acceptance_required: true, delegations: [offer({ can_respond: true }), offer({ id: "d3", can_respond: true })] });
const respondedTo = () => api.post.mock.calls.map(([url]) => url);
const savedAccepts = () => api.post.mockImplementation((url) => Promise.resolve({ data: { id: url.split("/")[2], status: "active" } }));
// Accepts d2, whose read of the signed-in user stays out past five seconds, then d3 once its Accept is back on.
const acceptBothPastTheWait = async () => {
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(refreshMe()).toHaveBeenCalledTimes(1));
  await act(async () => { jest.advanceTimersByTime(5000); });
  await waitFor(() => expect(screen.getByTestId("delegation-accept-d3")).not.toBeDisabled());
  const before = listed();
  fireEvent.click(screen.getByTestId("delegation-accept-d3"));
  await waitFor(() => expect(refreshMe()).toHaveBeenCalledTimes(2));  // sent at once, not held back for the first
  return before;
};

// refreshMe returns the user when it applies a read, and null when it drops one (the session or its identity version
// moved meanwhile) or the read fails.
const applied = { id: "me" };
// The first is applied and the second is not: dropped when it lands after the first, which moved the identity
// version, or failed when it lands before.
test.each([["in the order they were started", [0, 1]], ["the second first", [1, 0]]])(
  "two accepts, the first read of the signed-in user still out after five seconds and the second not applied: once both are done, %s, the signed-in user is read once more, alone, and only then the list", async (_name, order) => {
    jest.useFakeTimers();
    try {
      twoOffers(); savedAccepts();
      const reads = [deferred(), deferred(), deferred()];
      const outcome = [applied, null];
      let n = 0; mockAuth.current.refreshMe.mockImplementation(() => reads[n++]?.promise ?? new Promise(() => {}));  // a read more stays out
      const before = await acceptBothPastTheWait();
      await act(async () => { reads[order[0]].resolve(outcome[order[0]]); });
      await act(async () => {});
      expect(refreshMe()).toHaveBeenCalledTimes(2);  // not while a read is still out
      await act(async () => { reads[order[1]].resolve(outcome[order[1]]); });
      await waitFor(() => expect(refreshMe()).toHaveBeenCalledTimes(3));
      expect(listed()).toBe(before);  // the second accept's list read waits for that read too
      await act(async () => { reads[2].resolve(null); });
      await waitFor(() => expect(listed()).toBe(before + 1));
      await act(async () => {});
      expect(refreshMe()).toHaveBeenCalledTimes(3);
      expect(respondedTo()).toEqual(["/delegations/d2/respond", "/delegations/d3/respond"]);
    } finally { jest.useRealTimers(); }
  });

// The review of 99979bae: when the second read lands first and is applied, the first, landing later, is dropped (the
// identity version has moved since it was sent), so it can refuse nothing. The card read the list only once the first
// landed, five seconds at most, and then read the signed-in user once more, which could refuse that list read.
test("two accepts, the first read of the signed-in user still out after five seconds and the second's applied first: the list is read at once, and the first, landing later, is followed by no read more", async () => {
  jest.useFakeTimers();
  try {
    twoOffers(); savedAccepts();
    const reads = [deferred(), deferred()];
    let n = 0; mockAuth.current.refreshMe.mockImplementation(() => reads[n++]?.promise ?? Promise.resolve(null));  // a read more answers at once
    const before = await acceptBothPastTheWait();
    await act(async () => { reads[1].resolve(applied); });
    await waitFor(() => expect(listed()).toBe(before + 1));  // without waiting for the first
    await act(async () => { reads[0].resolve(null); });  // dropped
    await act(async () => {});
    expect(refreshMe()).toHaveBeenCalledTimes(2);
    expect(listed()).toBe(before + 1);
    expect(respondedTo()).toEqual(["/delegations/d2/respond", "/delegations/d3/respond"]);
  } finally { jest.useRealTimers(); }
});

// The re-check of 587038b8: once the second read is applied, the second accept goes on. A third accept, made while the
// first read is still out, waits for its own read, not for the first, which lands dropped and releases nothing.
test("three accepts, the first read of the signed-in user still out: once the second's is applied, the third's list read waits for its own read, and the first, landing dropped, releases nothing", async () => {
  jest.useFakeTimers();
  try {
    listing({ acceptance_required: true, delegations: [offer({ can_respond: true }), offer({ id: "d3", can_respond: true }), offer({ id: "d4", can_respond: true })] });
    savedAccepts();
    const reads = [deferred(), deferred(), deferred()];
    let n = 0; mockAuth.current.refreshMe.mockImplementation(() => reads[n++]?.promise ?? Promise.resolve(null));  // a read more answers at once
    const before = await acceptBothPastTheWait();
    await act(async () => { reads[1].resolve(applied); });
    await waitFor(() => expect(listed()).toBe(before + 1));
    await waitFor(() => expect(screen.getByTestId("delegation-accept-d4")).not.toBeDisabled());
    fireEvent.click(screen.getByTestId("delegation-accept-d4"));
    await waitFor(() => expect(refreshMe()).toHaveBeenCalledTimes(3));
    await act(async () => { reads[0].resolve(null); });  // the first, dropped
    await act(async () => {});
    expect(listed()).toBe(before + 1);  // the third accept still waits for its own read
    await act(async () => { reads[2].resolve(applied); });
    await waitFor(() => expect(listed()).toBe(before + 2));
    await act(async () => {});
    expect(refreshMe()).toHaveBeenCalledTimes(3);
    expect(respondedTo()).toEqual(["/delegations/d2/respond", "/delegations/d3/respond", "/delegations/d4/respond"]);
  } finally { jest.useRealTimers(); }
});

test("two accepts whose reads of the signed-in user do not overlap read it twice, no more", async () => {
  twoOffers(); savedAccepts();
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(screen.getByTestId("delegation-accept-d3")).not.toBeDisabled());
  fireEvent.click(screen.getByTestId("delegation-accept-d3"));
  await waitFor(() => expect(respondedTo()).toHaveLength(2));
  await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(2));
  await act(async () => {});
  expect(refreshMe()).toHaveBeenCalledTimes(2);
  expect(respondedTo()).toEqual(["/delegations/d2/respond", "/delegations/d3/respond"]);
});

test("two accepts, the first read of the signed-in user never answering and the second's not applied: the second's read is sent at once, and its list read waits five seconds at most for the first", async () => {
  jest.useFakeTimers();
  try {
    twoOffers(); savedAccepts();
    let n = 0; mockAuth.current.refreshMe.mockImplementation(() => (n++ === 0 ? new Promise(() => {}) : Promise.resolve(null)));
    const before = await acceptBothPastTheWait();
    await act(async () => { jest.advanceTimersByTime(4000); });
    expect(listed()).toBe(before);  // the first could still land, be applied, and refuse that read
    await act(async () => { jest.advanceTimersByTime(1000); });
    await waitFor(() => expect(listed()).toBe(before + 1));
    expect(refreshMe()).toHaveBeenCalledTimes(2);  // no read more while the first is out
    await waitFor(() => expect(screen.getByTestId("delegation-accept-d3")).not.toBeDisabled());
    expect(respondedTo()).toEqual(["/delegations/d2/respond", "/delegations/d3/respond"]);
  } finally { jest.useRealTimers(); }
});

// Stale reads: refreshMe drops a read that lands after the session changed. The read once more is asked for only for
// the account and barn the reads were started in, and only while the card is shown.
test.each([
  ["another account has signed in", () => { mockSession.userId = "other"; }],
  ["the active barn has changed", () => { mockSession.barn = "barn-b"; }],
  ["the session is being confirmed again", () => { mockSession.userId = null; }],
])("two overlapping reads of the signed-in user that land after %s are not followed by another", async (_name, change) => {
  jest.useFakeTimers();
  try {
    twoOffers(); savedAccepts();
    const reads = [deferred(), deferred()];
    let n = 0; mockAuth.current.refreshMe.mockImplementation(() => reads[n++]?.promise ?? Promise.resolve(null));  // a read more answers at once
    const before = await acceptBothPastTheWait();
    change();
    await act(async () => { reads[0].resolve(null); });
    await act(async () => { reads[1].resolve(null); });
    await waitFor(() => expect(listed()).toBe(before + 1));  // the second accept waits no longer
    await act(async () => {});
    expect(refreshMe()).toHaveBeenCalledTimes(2);
  } finally { jest.useRealTimers(); }
});

test("two overlapping reads of the signed-in user, the second sent once the active barn has changed, are followed by one more, for the barn active now", async () => {
  jest.useFakeTimers();
  try {
    twoOffers(); savedAccepts();
    const reads = [deferred(), deferred()];
    let n = 0; mockAuth.current.refreshMe.mockImplementation(() => reads[n++]?.promise ?? Promise.resolve(null));  // a read more answers at once
    render(<DelegationCard />);
    fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
    await waitFor(() => expect(refreshMe()).toHaveBeenCalledTimes(1));
    await act(async () => { jest.advanceTimersByTime(5000); });
    await waitFor(() => expect(screen.getByTestId("delegation-accept-d3")).not.toBeDisabled());
    mockSession.barn = "barn-b";
    fireEvent.click(screen.getByTestId("delegation-accept-d3"));
    await waitFor(() => expect(refreshMe()).toHaveBeenCalledTimes(2));
    await act(async () => { reads[0].resolve(null); });
    await act(async () => { reads[1].resolve(null); });
    await waitFor(() => expect(refreshMe()).toHaveBeenCalledTimes(3));  // the newest read's barn, not the first's
  } finally { jest.useRealTimers(); }
});

test("two overlapping reads of the signed-in user sent and landing while the session is being confirmed are not followed by another", async () => {
  jest.useFakeTimers();
  try {
    mockSession.userId = null;  // no account confirmed throughout: refreshMe would keep nothing read
    twoOffers(); savedAccepts();
    const reads = [deferred(), deferred()];
    let n = 0; mockAuth.current.refreshMe.mockImplementation(() => reads[n++]?.promise ?? Promise.resolve(null));  // a read more answers at once
    const before = await acceptBothPastTheWait();
    await act(async () => { reads[0].resolve(null); });
    await act(async () => { reads[1].resolve(null); });
    await waitFor(() => expect(listed()).toBe(before + 1));
    await act(async () => {});
    expect(refreshMe()).toHaveBeenCalledTimes(2);
  } finally { jest.useRealTimers(); }
});

test("two overlapping reads of the signed-in user that land after the card has gone are not followed by another", async () => {
  jest.useFakeTimers();
  try {
    twoOffers(); savedAccepts();
    const reads = [deferred(), deferred()];
    let n = 0; mockAuth.current.refreshMe.mockImplementation(() => reads[n++]?.promise ?? Promise.resolve(null));  // a read more answers at once
    const { unmount } = render(<DelegationCard />);
    fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
    await waitFor(() => expect(refreshMe()).toHaveBeenCalledTimes(1));
    await act(async () => { jest.advanceTimersByTime(5000); });
    await waitFor(() => expect(screen.getByTestId("delegation-accept-d3")).not.toBeDisabled());
    fireEvent.click(screen.getByTestId("delegation-accept-d3"));
    await waitFor(() => expect(refreshMe()).toHaveBeenCalledTimes(2));
    unmount();
    await act(async () => { reads[0].resolve(null); });
    await act(async () => { reads[1].resolve(null); });
    await act(async () => {});
    expect(refreshMe()).toHaveBeenCalledTimes(2);
  } finally { jest.useRealTimers(); }
});

// The lead's follow-up to #1870 (its known limits 2 and 3). The client refuses the response to a request sent before the
// session's identity version moved, as when a read of the signed-in user lands while an answer is on its way
// (lib/api.js: "The response belongs to an earlier session or barn." for a response, "The request belongs to an earlier
// session or barn." for an error). The answer may have been saved, so no toast says it failed: the card reads the
// signed-in user (for an accept), the list and the record, and the list shows what was saved.
// The client marks each such error (refusedOnReturn), and the card goes by that mark, not by its wording.
const REFUSED_ON_RETURN = ["The response belongs to an earlier session or barn.", "The request belongs to an earlier session or barn."];
const refusedOnReturn = (message) => Object.assign(new Error(message), { refusedOnReturn: true });
test.each(REFUSED_ON_RETURN)("an accept whose response the client refused (%s) shows no failure toast, and the card still reads the signed-in user, the list and the record", async (message) => {
  listing({ acceptance_required: true, delegations: [offer({ can_respond: true })] });
  api.post.mockRejectedValue(refusedOnReturn(message));
  render(<DelegationCard />);
  const accept = await screen.findByTestId("delegation-accept-d2");
  const before = listed();
  fireEvent.click(accept);
  await waitFor(() => expect(listed()).toBe(before + 1));
  await waitFor(() => expect(mockReviewSource).toHaveBeenCalledTimes(1));
  expect(refreshMe()).toHaveBeenCalledTimes(1);
  expect(toast.error).not.toHaveBeenCalled();
  expect(toast.success).not.toHaveBeenCalled();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test.each(REFUSED_ON_RETURN)("a decline whose response the client refused (%s) shows no failure toast, and the card still reads the list and the record", async (message) => {
  listing({ acceptance_required: true, delegations: [offer({ can_respond: true })] });
  api.post.mockRejectedValue(refusedOnReturn(message));
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-decline-d2"));
  const before = listed();
  fireEvent.click(screen.getByTestId("delegation-decline-confirm-d2"));
  await waitFor(() => expect(listed()).toBe(before + 1));
  await waitFor(() => expect(mockReviewSource).toHaveBeenCalledTimes(1));
  expect(toast.error).not.toHaveBeenCalled();
  expect(toast.success).not.toHaveBeenCalled();
  expect(refreshMe()).not.toHaveBeenCalled();
});

// The client's refusals before a request is sent: nothing was saved, so the toast still says so.
test.each([
  "This request belongs to an earlier confirmed session.",
  "Confirm the current signed-in session before continuing.",
  "This saved work belongs to another session.",
  "The queued work belongs to another active barn.",
  "The signed-in session changed in another tab. Reload to confirm your access.",
])("an accept the client refused to send (%s) still says it could not accept", async (message) => {
  listing({ acceptance_required: true, delegations: [offer({ can_respond: true })] });
  api.post.mockRejectedValue(new Error(message));
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Could not accept"));
});

// The lead's follow-up to #1870 (its known limit 2): a grant sent while the card's read of the signed-in user is out has
// its response refused when that read lands. Offer is held from the moment an accept is sent until it is done: while its
// request is out (the client sets no time limit on it), then while its reads are, ME_WAIT_MS at most for those.
const offerForm = () => {
  fireEvent.change(screen.getByTestId("delegation-to"), { target: { value: "g1" } });
  fireEvent.click(screen.getByTestId("delegation-cap-incident:resolve"));
  fireEvent.change(screen.getByTestId("delegation-until"), { target: { value: "2026-12-20T18:00" } });
  fireEvent.change(screen.getByTestId("delegation-reason"), { target: { value: "Show weekend" } });
};
const delegatorWithAnOffer = () => listing({ acceptance_required: true, can_delegate: true, delegable_capabilities: ["incident:resolve"], delegations: [offer({ can_respond: true })] });

test("Offer is held while an accept waits for its read of the signed-in user, and can be sent once that read is done", async () => {
  delegatorWithAnOffer();
  api.post.mockResolvedValue({ data: { id: "d2", status: "active" } });
  const me = deferred(); mockAuth.current.refreshMe.mockReturnValue(me.promise);
  render(<DelegationCard />);
  const accept = await screen.findByTestId("delegation-accept-d2");
  offerForm();
  expect(screen.getByTestId("delegation-submit")).not.toBeDisabled();
  fireEvent.click(accept);
  await waitFor(() => expect(refreshMe()).toHaveBeenCalledTimes(1));
  expect(screen.getByTestId("delegation-submit")).toBeDisabled();
  fireEvent.submit(screen.getByTestId("delegation-form"));  // as a click that lands before the render that turns it off
  await act(async () => {});
  expect(mockAccessExecute).not.toHaveBeenCalled();
  await act(async () => { me.resolve({ id: "me" }); });
  await waitFor(() => expect(screen.getByTestId("delegation-submit")).not.toBeDisabled());
  fireEvent.click(screen.getByTestId("delegation-submit"));
  await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledTimes(1));
  expect(mockAccessExecute).toHaveBeenCalledWith("grant", expect.objectContaining({ to_user_id: "g1", reason: "Show weekend" }));
});

test("Offer is held five seconds at most for a read of the signed-in user that never answers", async () => {
  jest.useFakeTimers();
  try {
    delegatorWithAnOffer();
    api.post.mockResolvedValue({ data: { id: "d2", status: "active" } });
    mockAuth.current.refreshMe.mockReturnValue(new Promise(() => {}));  // never answers
    render(<DelegationCard />);
    const accept = await screen.findByTestId("delegation-accept-d2");
    offerForm();
    fireEvent.click(accept);
    await waitFor(() => expect(refreshMe()).toHaveBeenCalledTimes(1));
    await act(async () => { jest.advanceTimersByTime(4000); });
    expect(screen.getByTestId("delegation-submit")).toBeDisabled();
    await act(async () => { jest.advanceTimersByTime(1000); });
    await waitFor(() => expect(screen.getByTestId("delegation-submit")).not.toBeDisabled());
    fireEvent.click(screen.getByTestId("delegation-submit"));
    await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledTimes(1));
  } finally { jest.useRealTimers(); }
});

test("a decline, which reads nothing, holds no Offer while it is on its way", async () => {
  delegatorWithAnOffer();
  const post = deferred(); api.post.mockReturnValue(post.promise);
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-decline-d2"));
  offerForm();
  fireEvent.click(screen.getByTestId("delegation-decline-confirm-d2"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(screen.getByTestId("delegation-submit")).not.toBeDisabled();
  fireEvent.click(screen.getByTestId("delegation-submit"));
  await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledTimes(1));
  await act(async () => { post.resolve({ data: { id: "d2", status: "declined" } }); });
});

test("the card goes by the client's mark on an error it refused on return, not by the error's wording", async () => {
  listing({ acceptance_required: true, delegations: [offer({ can_respond: true })] });
  api.post.mockRejectedValue(refusedOnReturn("Reworded: what came back was for an earlier session."));
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(mockReviewSource).toHaveBeenCalledTimes(1));
  expect(refreshMe()).toHaveBeenCalledTimes(1);
  expect(toast.error).not.toHaveBeenCalled();
});

// The review of #1911: the read of the signed-in user an accept is followed by moves the session's identity version, so
// the client refuses the response to any request still on its way when it lands. An accept and the editor's commands
// (Offer, Confirm revoke, Confirm withdraw) are not sent together: those are held from the moment an accept is sent
// until it is done (its request, then its reads, ME_WAIT_MS at most for those), and Accept is held while any of them is
// on its way. A read that lands after the hold can still have a command's response refused (DelegationCard.jsx says
// when). Clicks read this from refs, as they are when the click lands: in one act, a second click lands before the
// render of the first.
const deferredFailure = () => { let reject; const promise = new Promise((_, no) => { reject = no; }); return { promise, reject }; };

test("Offer is held from the moment an accept is sent: an Offer in the same frame as the Accept click sends nothing", async () => {
  delegatorWithAnOffer();
  const post = deferred(); api.post.mockReturnValue(post.promise);
  const me = deferred(); mockAuth.current.refreshMe.mockReturnValue(me.promise);
  render(<DelegationCard />);
  const accept = await screen.findByTestId("delegation-accept-d2");
  offerForm();
  act(() => { fireEvent.click(accept); fireEvent.submit(screen.getByTestId("delegation-form")); });
  await act(async () => {});
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(mockAccessExecute).not.toHaveBeenCalled();
  expect(screen.getByTestId("delegation-submit")).toBeDisabled();  // while the accept's own request is on its way
  await act(async () => { post.resolve({ data: { id: "d2", status: "active" } }); });
  await waitFor(() => expect(refreshMe()).toHaveBeenCalledTimes(1));
  expect(screen.getByTestId("delegation-submit")).toBeDisabled();  // and while its read of the signed-in user is out
  await act(async () => { me.resolve({ id: "me" }); });
  await waitFor(() => expect(screen.getByTestId("delegation-submit")).not.toBeDisabled());
  fireEvent.click(screen.getByTestId("delegation-submit"));
  await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledTimes(1));
});

test("an accept refused outright (a 403) reads nothing, and Offer is free again once it is back", async () => {
  delegatorWithAnOffer();
  const post = deferredFailure(); api.post.mockReturnValue(post.promise);
  render(<DelegationCard />);
  const accept = await screen.findByTestId("delegation-accept-d2");
  offerForm();
  fireEvent.click(accept);
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(screen.getByTestId("delegation-submit")).toBeDisabled();
  await act(async () => { post.reject({ response: { status: 403, data: { detail: "Not yours to answer" } } }); });
  await waitFor(() => expect(screen.getByTestId("delegation-submit")).not.toBeDisabled());
  expect(refreshMe()).not.toHaveBeenCalled();
  expect(toast.error).toHaveBeenCalledWith("Not yours to answer");
});

const delegatorWithBoth = () => listing({ acceptance_required: true, can_delegate: true, delegable_capabilities: ["incident:resolve"], delegations: [
  offer({ id: "d1", from_name: "Me", status: "active", live: true }),
  offer({ id: "d4", from_name: "Me", status: "pending", can_withdraw: true }),
  offer({ can_respond: true }),
] });

test.each([["revoke", "d1", "Confirm revoke", "Reason for revoking delegation"], ["withdraw", "d4", "Confirm withdraw", "Reason for withdrawing the offer"]])(
  "Confirm %s is held from the moment an accept is sent until its read of the signed-in user is done", async (verb, id, label, field) => {
    delegatorWithBoth();
    const post = deferred(); api.post.mockReturnValue(post.promise);
    const me = deferred(); mockAuth.current.refreshMe.mockReturnValue(me.promise);
    render(<DelegationCard />);
    fireEvent.click(await screen.findByTestId(`delegation-${verb}-${id}`));
    fireEvent.change(screen.getByLabelText(field), { target: { value: "Cover ended" } });
    expect(screen.getByText(label)).toBeEnabled();
    act(() => { fireEvent.click(screen.getByTestId("delegation-accept-d2")); fireEvent.click(screen.getByText(label)); });
    await act(async () => {});
    expect(mockAccessExecute).not.toHaveBeenCalled();
    expect(screen.getByText(label)).toBeDisabled();
    await act(async () => { post.resolve({ data: { id: "d2", status: "active" } }); });
    await waitFor(() => expect(refreshMe()).toHaveBeenCalledTimes(1));
    expect(screen.getByText(label)).toBeDisabled();
    await act(async () => { me.resolve({ id: "me" }); });
    await waitFor(() => expect(screen.getByText(label)).toBeEnabled());
    fireEvent.click(screen.getByText(label));
    await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledWith("revoke", expect.objectContaining({ delegation_id: id, reason: "Cover ended" })));
  });

test("Accept is held while an Offer is on its way: an Accept in the same frame as the Offer sends nothing", async () => {
  delegatorWithAnOffer();
  const grant = deferred(); mockAccessExecute.mockReturnValue(grant.promise);
  api.post.mockResolvedValue({ data: { id: "d2", status: "active" } });
  render(<DelegationCard />);
  const accept = await screen.findByTestId("delegation-accept-d2");
  offerForm();
  act(() => { fireEvent.submit(screen.getByTestId("delegation-form")); fireEvent.click(accept); });
  await act(async () => {});
  expect(mockAccessExecute).toHaveBeenCalledTimes(1);
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByTestId("delegation-accept-d2")).toBeDisabled();
  await act(async () => { grant.resolve({ data: { id: "d9" } }); });
  await waitFor(() => expect(screen.getByTestId("delegation-accept-d2")).not.toBeDisabled());
  fireEvent.click(screen.getByTestId("delegation-accept-d2"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][0]).toBe("/delegations/d2/respond");
});

test("Accept is held while a revoke is on its way: an Accept in the same frame as Confirm revoke sends nothing", async () => {
  delegatorWithBoth();
  const revoked = deferred(); mockAccessExecute.mockReturnValue(revoked.promise);
  api.post.mockResolvedValue({ data: { id: "d2", status: "active" } });
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-revoke-d1"));
  fireEvent.change(screen.getByLabelText("Reason for revoking delegation"), { target: { value: "Cover ended" } });
  act(() => { fireEvent.click(screen.getByText("Confirm revoke")); fireEvent.click(screen.getByTestId("delegation-accept-d2")); });
  await act(async () => {});
  expect(mockAccessExecute).toHaveBeenCalledWith("revoke", expect.objectContaining({ delegation_id: "d1" }));
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByTestId("delegation-accept-d2")).toBeDisabled();
  await act(async () => { revoked.resolve({ data: { id: "d1", status: "revoked" } }); });
  await waitFor(() => expect(screen.getByTestId("delegation-accept-d2")).not.toBeDisabled());
});

test("Accept stays held while one command is on its way though another sent with it is back", async () => {
  // The review of fd78e2e5: Accept is held while any Offer, revoke or withdrawal is out, not only the last one sent.
  // The revoke comes back with nothing, as the editor answers a command sent before an earlier one is back
  // (useCareEditor returns null until the first is back).
  delegatorWithBoth();
  const grant = deferred(); const revoked = deferred();
  mockAccessExecute.mockImplementation((action) => (action === "grant" ? grant.promise : revoked.promise));
  api.post.mockResolvedValue({ data: { id: "d2", status: "active" } });
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-revoke-d1"));
  fireEvent.change(screen.getByLabelText("Reason for revoking delegation"), { target: { value: "Cover ended" } });
  offerForm();
  act(() => { fireEvent.submit(screen.getByTestId("delegation-form")); fireEvent.click(screen.getByText("Confirm revoke")); });
  await act(async () => {});
  expect(mockAccessExecute.mock.calls.map(([action]) => action)).toEqual(["grant", "revoke"]);
  expect(screen.getByTestId("delegation-accept-d2")).toBeDisabled();
  await act(async () => { revoked.resolve(null); });
  expect(screen.getByTestId("delegation-accept-d2")).toBeDisabled();   // the revoke is back, the Offer is not
  await act(async () => { grant.resolve({ data: { id: "d9" } }); });
  await waitFor(() => expect(screen.getByTestId("delegation-accept-d2")).not.toBeDisabled());
  fireEvent.click(screen.getByTestId("delegation-accept-d2"));   // and a click is sent, not only shown as free
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/delegations/d2/respond", { decision: "accept" }, mockScope));
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("Accept stays held while a revoke is on its way though an Offer sent with it is back", async () => {
  // The review of b2aba8dc: the other way round. Confirm revoke is sent first, and the Offer sent in the same frame comes
  // back with nothing, as the editor answers it before the revoke is back.
  delegatorWithBoth();
  const granted = deferred(); const revoked = deferred();
  mockAccessExecute.mockImplementation((action) => (action === "grant" ? granted.promise : revoked.promise));
  api.post.mockResolvedValue({ data: { id: "d2", status: "active" } });
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-revoke-d1"));
  fireEvent.change(screen.getByLabelText("Reason for revoking delegation"), { target: { value: "Cover ended" } });
  offerForm();
  act(() => { fireEvent.click(screen.getByText("Confirm revoke")); fireEvent.submit(screen.getByTestId("delegation-form")); });
  await act(async () => {});
  expect(mockAccessExecute.mock.calls.map(([action]) => action)).toEqual(["revoke", "grant"]);
  expect(screen.getByTestId("delegation-accept-d2")).toBeDisabled();
  await act(async () => { granted.resolve(null); });
  expect(screen.getByTestId("delegation-accept-d2")).toBeDisabled();   // the Offer is back, the revoke is not
  await act(async () => { revoked.resolve({ data: { id: "d1", status: "revoked" } }); });
  await waitFor(() => expect(screen.getByTestId("delegation-accept-d2")).not.toBeDisabled());
  fireEvent.click(screen.getByTestId("delegation-accept-d2"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/delegations/d2/respond", { decision: "accept" }, mockScope));
  expect(api.post).toHaveBeenCalledTimes(1);
});
