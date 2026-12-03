// G1 WS-E (ES-FEAT-IDENTITY-012): a manager delegates a capability to a named person for a window with a reason.
// FF-04-R004 PR 2: with offers on (the listing says acceptance_required), a delegation is an offer the person it names
// accepts or declines here, and the delegator or a manager can withdraw it; with them off the card is as it was.
import React from "react";
const mockAccessExecute = jest.fn();
const mockRefreshSource = jest.fn();
const mockReviewSource = jest.fn();
const mockScope = { _expectedUser: "me", _expectedBarn: "barn" };
const mockEditorState = { pending: null };
const mockAccessForms = {};
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: options => {
  mockAccessForms[options.name] = options;
  return { disabled: false, locked: false, pending: mockEditorState.pending, busy: false, recovery: { status: "inactive" }, read: require("../lib/api").api.get, refreshSource: mockRefreshSource, reviewSource: mockReviewSource, requestConfig: mockScope,
    guardLeave: action => action(), execute: async (action, data) => { const result = await mockAccessExecute(action, data); if (result) await options.onSuccess?.(result.data, action); return result; }
  };
} }));
beforeEach(() => { mockAccessExecute.mockReset(); mockAccessExecute.mockResolvedValue({ data: { ok: true } }); });

import { act, render, screen, fireEvent, waitFor } from "@testing-library/react";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s }));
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
beforeEach(() => { api.get.mockReset(); api.post.mockReset(); toast.success.mockReset(); toast.error.mockReset(); mockRefreshSource.mockReset(); mockReviewSource.mockReset(); mockEditorState.pending = null; });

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
  // The answer changed a row the editor reviews. With nothing typed and nothing in flight there is no input to
  // protect, so the editor's baseline is read again quietly.
  expect(mockRefreshSource).toHaveBeenCalledTimes(1);
  expect(mockReviewSource).not.toHaveBeenCalled();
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
  expect(mockRefreshSource).toHaveBeenCalledTimes(1);
  expect(mockReviewSource).not.toHaveBeenCalled();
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

test.each([["a draft typed in the form", "draft"], ["an editor action still in flight", "pending"]])(
  "after an answer with %s, the editor shows the current record for review and keeps its baseline", async (_name, state) => {
    listing({ acceptance_required: true, can_delegate: true, delegable_capabilities: ["incident:resolve"], delegations: [offer({ can_respond: true })] });
    api.post.mockResolvedValue({ data: { id: "d2", status: "active" } });
    if (state === "pending") mockEditorState.pending = { request_id: "r1", action: "grant" };
    render(<DelegationCard />);
    await screen.findByTestId("delegation-accept-d2");
    if (state === "draft") fireEvent.change(screen.getByTestId("delegation-reason"), { target: { value: "Half typed" } });
    fireEvent.click(screen.getByTestId("delegation-accept-d2"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Accepted"));
    expect(mockReviewSource).toHaveBeenCalledTimes(1);
    expect(mockRefreshSource).not.toHaveBeenCalled();
  });
