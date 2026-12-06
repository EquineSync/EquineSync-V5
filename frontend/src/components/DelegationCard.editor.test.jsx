// FF-04-R004 PR 2: the card with the real useCareEditor (only useRegisteredEditor and the api are stood in for), so the
// editor's baseline and review after an answer are the hook's own. The acting lead's review on #1778 (30 Nov) and the
// batched review of its fix: after an Accept or Decline, the current record becomes the baseline quietly only if, when
// it arrives, nothing newer stands, nothing is typed, no command is in flight and no review of the person's is open or
// still loading; a draft keeps its baseline and sees the review; a review the person opened is never accepted for them;
// a newer baseline is never replaced by an older review.
import React from "react";
const mockRegistered = { pending: false, opts: null };
jest.mock("../hooks/useRegisteredEditor", () => ({ __esModule: true, default: (opts) => {
  const { useState } = require("react");
  const [error, setError] = useState("");
  mockRegistered.opts = opts;
  return { capture: () => () => true, locked: false, barnId: "barn", recovery: { status: "ready", ready: true }, requestConfig: {},
    pending: mockRegistered.pending, pendingAttempt: null, busy: false, error, setError, execute: async () => null,
    check: async () => null, guardLeave: (action) => action(), disabled: false };
} }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s }));
import { act, render, screen, fireEvent, waitFor } from "@testing-library/react";
import { api } from "../lib/api";
import DelegationCard from "./DelegationCard";

const SOURCE = "/editor-sources/care_editor_access_delegation";
const deferred = () => { let resolve, reject; const promise = new Promise((r, j) => { resolve = r; reject = j; }); return { promise, resolve, reject }; };
const offer = (extra = {}) => ({ id: "d2", from_name: "Ada", to_name: "Gus", capabilities: ["incident:resolve"], starts_at: "2026-12-01",
  ends_at: "2026-12-05", reason: "Show weekend", status: "pending", live: false, lapsed: false, can_respond: true, can_withdraw: false, ...extra });
let sources;
const setup = (canDelegate) => {
  sources = [];
  api.get.mockImplementation((url, config) => {
    if (url === "/delegations") return Promise.resolve({ data: { acceptance_required: true, can_delegate: canDelegate, active_for_me: [],
      delegable_capabilities: ["incident:resolve"], delegations: [offer()] } });
    if (url === "/staff-portal/staff-directory") return Promise.resolve({ data: [{ id: "g1", full_name: "Gus Groom", role: "groom" }] });
    if (url === SOURCE) { const d = deferred(); sources.push({ review: Boolean(config?.params?.review), d }); return d.promise; }
    return Promise.resolve({ data: [] });
  });
};
const base = () => mockRegistered.opts.baseVersion;
const panel = () => screen.queryByTestId("care-source-review");
const firstBase = async (version = "v0") => {
  await waitFor(() => expect(sources).toHaveLength(1));
  await act(async () => { sources[0].d.resolve({ data: { source_version: version } }); });
  expect(base()).toBe(version);
};
beforeEach(() => { api.get.mockReset(); api.post.mockReset(); mockRegistered.pending = false; });

test("someone who cannot delegate answers, and no review is fetched", async () => {
  setup(false);
  api.post.mockResolvedValue({ data: {} });
  render(<DelegationCard />);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  await act(async () => {});
  expect(sources).toHaveLength(0);
});

test("with nothing typed, the review after an answer quietly becomes the baseline", async () => {
  setup(true);
  api.post.mockResolvedValue({ data: {} });
  render(<DelegationCard />);
  await firstBase();
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(sources).toHaveLength(2));
  expect(sources[1].review).toBe(true);
  await act(async () => { sources[1].d.resolve({ data: { source_version: "v1", review: [] } }); });
  expect(base()).toBe("v1");
  expect(panel()).not.toBeInTheDocument();
});

test.each([
  ["the reason", () => fireEvent.change(screen.getByTestId("delegation-reason"), { target: { value: "Half typed" } })],
  ["the person", () => fireEvent.change(screen.getByTestId("delegation-to"), { target: { value: "g1" } })],
  ["a capability", () => fireEvent.click(screen.getByTestId("delegation-cap-incident:resolve"))],
  ["the date", () => fireEvent.change(screen.getByTestId("delegation-until"), { target: { value: "2026-12-20T18:00" } })],
])("a draft of %s started while the answer's review is outstanding keeps its baseline, and the review opens", async (_field, type) => {
  setup(true);
  api.post.mockResolvedValue({ data: {} });
  render(<DelegationCard />);
  await firstBase();
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(sources).toHaveLength(2));
  type();
  await act(async () => { sources[1].d.resolve({ data: { source_version: "v1", review: [] } }); });
  expect(base()).toBe("v0");
  expect(panel()).toBeInTheDocument();
});

test("a review the person opened themselves is never accepted for them; the answer's review updates it", async () => {
  setup(true);
  const answer = deferred(); api.post.mockReturnValue(answer.promise);
  render(<DelegationCard />);
  await waitFor(() => expect(sources).toHaveLength(1));
  await act(async () => { sources[0].d.reject(new Error("offline")); });
  fireEvent.click(await screen.findByText("Review current saved information"));   // the person's own review
  await waitFor(() => expect(sources).toHaveLength(2));
  fireEvent.click(screen.getByTestId("delegation-accept-d2"));
  await act(async () => { answer.resolve({ data: {} }); });
  await waitFor(() => expect(sources).toHaveLength(3));                           // the answer's review
  await act(async () => { sources[1].d.resolve({ data: { source_version: "v-own", review: [] } }); });
  expect(base()).toBe("");
  expect(panel()).toBeInTheDocument();
  await act(async () => { sources[2].d.resolve({ data: { source_version: "v-after-answer", review: [] } }); });
  expect(base()).toBe("");                                                        // still the person's to accept
  expect(panel()).toBeInTheDocument();
  fireEvent.click(screen.getByText("Use these reviewed values as the starting version"));
  expect(base()).toBe("v-after-answer");                                          // the newest record they were shown
});

// The acting lead's review of a7cc2c26 (6 Dec): the opposite response order. The person asks for a review, answers the
// offer while it is still loading, and the answer's review arrives first. The person's request is open from the moment
// they ask, so nothing is accepted for them; their older response, arriving last, never replaces the newer review; and
// the starting version changes only when they accept.
test("a review the person asked for stays theirs from the moment they ask, even when the answer's review arrives first", async () => {
  setup(true);
  const answer = deferred(); api.post.mockReturnValue(answer.promise);
  render(<DelegationCard />);
  await waitFor(() => expect(sources).toHaveLength(1));
  await act(async () => { sources[0].d.reject(new Error("offline")); });
  fireEvent.click(await screen.findByText("Review current saved information"));   // the person's own review, still loading
  await waitFor(() => expect(sources).toHaveLength(2));
  fireEvent.click(screen.getByTestId("delegation-accept-d2"));
  await act(async () => { answer.resolve({ data: {} }); });
  await waitFor(() => expect(sources).toHaveLength(3));                           // the answer's review
  await act(async () => { sources[2].d.resolve({ data: { source_version: "v-after-answer", review: [{ label: "after the answer", values: {} }] } }); });
  expect(base()).toBe("");                                                        // nothing accepted for them
  expect(panel()).toHaveTextContent("after the answer");
  await act(async () => { sources[1].d.resolve({ data: { source_version: "v-own-older", review: [{ label: "before the answer", values: {} }] } }); });
  expect(panel()).toHaveTextContent("after the answer");                          // the older response does not replace it
  expect(panel()).not.toHaveTextContent("before the answer");
  expect(base()).toBe("");
  fireEvent.click(screen.getByText("Use these reviewed values as the starting version"));
  expect(base()).toBe("v-after-answer");                                          // only on their acceptance
  expect(panel()).not.toBeInTheDocument();
});

test("a command that finishes while the answer's review is outstanding keeps its newer baseline", async () => {
  setup(true);
  api.post.mockResolvedValue({ data: {} });
  render(<DelegationCard />);
  await firstBase("v0");
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(sources).toHaveLength(2));                           // the answer's review, computed now
  await act(async () => { mockRegistered.opts.onSuccess({ ok: true }, "grant"); });  // an earlier grant completes
  await waitFor(() => expect(sources).toHaveLength(3));
  expect(sources[2].review).toBe(false);                                          // the editor's own refresh
  await act(async () => { sources[2].d.resolve({ data: { source_version: "v2-after-grant" } }); });
  expect(base()).toBe("v2-after-grant");
  await act(async () => { sources[1].d.resolve({ data: { source_version: "v1-before-grant", review: [] } }); });
  expect(base()).toBe("v2-after-grant");
  expect(panel()).not.toBeInTheDocument();
});

test("a command pending when the answer's review arrives keeps its baseline", async () => {
  setup(true);
  api.post.mockResolvedValue({ data: {} });
  const view = render(<DelegationCard />);
  await firstBase("v0");
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(sources).toHaveLength(2));
  mockRegistered.pending = true;
  view.rerender(<DelegationCard />);
  await act(async () => { sources[1].d.resolve({ data: { source_version: "v1", review: [] } }); });
  expect(base()).toBe("v0");
  expect(panel()).not.toBeInTheDocument();                                        // held: the review waits behind the pending command
});

// Focused review of 1bdc3841: a grant's own refresh is asked, the person types and answers an offer, and the answer's
// review opens before the refresh fails. The failure still flags the record: the baseline from before the grant is kept
// and the person is told to check it again before submitting.
test("a grant's own refresh that fails after the answer's review has opened still flags the record", async () => {
  setup(true);
  api.post.mockResolvedValue({ data: {} });
  render(<DelegationCard />);
  await firstBase("v0");
  act(() => { mockRegistered.opts.onSuccess({ ok: true }, "grant"); });
  await waitFor(() => expect(sources).toHaveLength(2));
  expect(sources[1].review).toBe(false);                                          // the editor's own refresh
  fireEvent.change(screen.getByTestId("delegation-reason"), { target: { value: "Next one" } });
  fireEvent.click(screen.getByTestId("delegation-accept-d2"));
  await waitFor(() => expect(sources).toHaveLength(3));                           // the answer's review, asked after
  await act(async () => { sources[2].d.resolve({ data: { source_version: "v2-after-answer", review: [] } }); });
  expect(panel()).toBeInTheDocument();
  await act(async () => { sources[1].d.reject(new Error("offline")); });
  expect(base()).toBe("v0");
  expect(screen.getByRole("alert")).toHaveTextContent(/could not be checked/);
});

// Second focused review (of bce09252): a review read before a grant closes when the grant's own refresh fails, so the
// version from before the grant can no longer become the starting version.
test("a review read before a grant closes when the grant's own refresh fails", async () => {
  setup(true);
  api.post.mockResolvedValue({ data: {} });
  render(<DelegationCard />);
  await firstBase("v0");
  fireEvent.change(screen.getByTestId("delegation-reason"), { target: { value: "typed" } });
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(sources).toHaveLength(2));
  await act(async () => { sources[1].d.resolve({ data: { source_version: "v1-before-grant", review: [] } }); });
  expect(panel()).toBeInTheDocument();
  act(() => { mockRegistered.opts.onSuccess({ ok: true }, "grant"); });
  await waitFor(() => expect(sources).toHaveLength(3));
  await act(async () => { sources[2].d.reject(new Error("offline")); });
  expect(screen.getByRole("alert")).toHaveTextContent(/could not be checked/);
  expect(panel()).not.toBeInTheDocument();
  expect(base()).toBe("v0");
});

// An answer whose response was lost may have been saved, so the record is read again (never the answer resent); one the
// server refused changed nothing, so nothing is read.
test("an answer whose outcome is unknown reads the record again, and with nothing typed it quietly becomes the baseline", async () => {
  setup(true);
  api.post.mockRejectedValue(new Error("Network Error"));
  render(<DelegationCard />);
  await firstBase("v0");
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(sources).toHaveLength(2));
  expect(sources[1].review).toBe(true);
  await act(async () => { sources[1].d.resolve({ data: { source_version: "v1", review: [] } }); });
  expect(base()).toBe("v1");
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("an answer the server refuses asks for no review of the record", async () => {
  setup(true);
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "This offer can no longer be accepted" } } });
  render(<DelegationCard />);
  await firstBase("v0");
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  await act(async () => {});
  expect(sources).toHaveLength(1);
  expect(base()).toBe("v0");
});
