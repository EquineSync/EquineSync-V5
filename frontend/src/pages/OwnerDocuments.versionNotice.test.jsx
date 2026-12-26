// FF-30-R013 PR A (COMMS_FEATURES=signer_copy_version_notice): the copy a signer was sent says, in words, whether a
// newer version of the agreement has been issued since. Their copy stays what is shown and what they sign; the notice
// acts on nothing. While on, the route always sends copy_status, the status of the reader's own copy
// (core/signer_copies._current_version), so every answer here carries it (the lead, #1701 comment 7667143793).
import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, fmtDate: value => `date(${value})` }));
import { api } from "../lib/api";
import OwnerDocuments from "./OwnerDocuments";

const COPY = { request_id: "r1", title: "Boarding agreement", version: 3, sha256: "a".repeat(64), sent_at: "2026-11-10T12:00:00Z",
  text: "Boarding agreement\n1. Board is due on the 1st.\n" };
const doc = { id: "r1", kind: "document_request", display_name: "Agreement r1", document_type: "boarding_facility_services_agreement",
  status: "sent", required_signer_count: 1, sent_text_available: true };
const CHANGED = "A newer version of this agreement has been issued since your copy was sent. Your copy is version 3; the current version is 4. "
  + "Your signature goes on the copy you were sent, not on the current version. Ask the sender if you need the current one.";
const CURRENT = "This is the current version.";
const UNKNOWN = "Whether this is the current version couldn't be checked.";

async function open(copy, status = "sent") {
  api.get.mockImplementation(url => {
    if (url === "/owner-portal/documents") return Promise.resolve({ data: { documents: [{ ...doc, status }], live_signing_enabled: false } });
    if (url.endsWith("/sent-text")) return Promise.resolve({ data: copy });
    return Promise.reject(new Error(`unexpected ${url}`));
  });
  await act(async () => { render(<OwnerDocuments />); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Read the Agreement You Were Sent" })); });
}

beforeEach(() => jest.clearAllMocks());

test("a newer version is said in words, with both versions, and the copy sent is still what is shown", async () => {
  await open({ ...COPY, current_version: 4, newer_version_since_sent: true, copy_status: "sent" });
  const notice = screen.getByText(CHANGED);
  expect(notice).toHaveAttribute("role", "status");
  expect(screen.getByRole("heading", { name: "Version 3, as Sent to You on date(2026-11-10T12:00:00Z)" })).toBeInTheDocument();
  expect(screen.getByLabelText("Agreement text").textContent).toBe(COPY.text);
});

// An adult signs first and the barn countersigns after; the agreement stays open in between, and no signer's own
// signature is recorded (core/docusign_envelopes.resolve_signers), so an open agreement's wording holds either way.
test.each(["sent", "viewed"])("while the agreement is %s it never says they still have to sign", async (status) => {
  await open({ ...COPY, current_version: 4, newer_version_since_sent: true, copy_status: status }, status);
  expect(screen.getByText(CHANGED)).toHaveAttribute("role", "status");
  expect(screen.queryByText(/the one you sign\./)).toBeNull();
});

test("for a signed agreement the copy sent is the one they signed", async () => {
  await open({ ...COPY, current_version: 4, newer_version_since_sent: true, copy_status: "completed" }, "completed");
  expect(screen.getByText("A newer version of this agreement has been issued since your copy was sent. Your copy is version 3; the current "
    + "version is 4. The copy you were sent is the one you signed. Ask the sender if you need the current one.")).toHaveAttribute("role", "status");
});

test.each(["voided", "expired", "declined"])("for a %s agreement it says nothing about signing that copy", async (status) => {
  await open({ ...COPY, current_version: 4, newer_version_since_sent: true, copy_status: status }, status);
  expect(screen.getByText("A newer version of this agreement has been issued since your copy was sent. Your copy is version 3; the current "
    + "version is 4. Ask the sender if you need the current one.")).toHaveAttribute("role", "status");
});

const NO_SIGN = "A newer version of this agreement has been issued since your copy was sent. Your copy is version 3; the current "
  + "version is 4. Ask the sender if you need the current one.";

// A guardian reads their own copy, whose status can differ from the agreement's (core/guardian_envelopes.settle).
test.each([
  ["completed", "voided", "another guardian signed and this copy was voided"],
  ["completed", "sent", "another guardian signed and this copy is not yet voided"],
  ["sent", "declined", "this copy was declined while another is still open"],
])("agreement %s, own copy %s (%s): nothing is said about signing that copy", async (status, own) => {
  await open({ ...COPY, current_version: 4, newer_version_since_sent: true, copy_status: own }, status);
  expect(screen.getByText(NO_SIGN)).toHaveAttribute("role", "status");
});

test("a guardian whose own copy is the one signed is told so", async () => {
  await open({ ...COPY, current_version: 4, newer_version_since_sent: true, copy_status: "completed" }, "completed");
  expect(screen.getByText("A newer version of this agreement has been issued since your copy was sent. Your copy is version 3; the current "
    + "version is 4. The copy you were sent is the one you signed. Ask the sender if you need the current one.")).toBeInTheDocument();
});

// Only the reader's own copy says whether they signed it: a copy whose own status isn't given never borrows the
// agreement's (a guardian whose copy was voided would be told they signed it). The route always gives it while on.
test("a copy whose own status isn't given says nothing about having signed it", async () => {
  await open({ ...COPY, current_version: 4, newer_version_since_sent: true, copy_status: null }, "completed");
  expect(screen.getByText(NO_SIGN)).toHaveAttribute("role", "status");
  expect(screen.queryByText(/the one you signed/)).toBeNull();
});

test("a copy that is still current says so", async () => {
  await open({ ...COPY, current_version: 3, newer_version_since_sent: false, copy_status: "sent" });
  expect(screen.getByText(CURRENT)).toHaveAttribute("role", "status");
  expect(screen.queryByText(CHANGED)).toBeNull();
});

test("when the current version can't be checked it says so, never that the copy is current", async () => {
  await open({ ...COPY, current_version: null, newer_version_since_sent: null, copy_status: "sent" });
  expect(screen.getByText(UNKNOWN)).toHaveAttribute("role", "status");
  expect(screen.queryByText(CURRENT)).toBeNull();
});

test("switched off (no notice in the answer) the pane is as before", async () => {
  await open(COPY);
  expect(screen.getByLabelText("Agreement text").textContent).toBe(COPY.text);
  for (const words of [CHANGED, CURRENT, UNKNOWN]) expect(screen.queryByText(words)).toBeNull();
});

// The text sent never changes, so it is kept once read; whether it is current can, so it is checked again on each reopen.
const toggleButton = name => screen.getByRole("button", { name });
const hide = async () => { await act(async () => { fireEvent.click(toggleButton("Hide the Agreement You Were Sent")); }); };
// A person's click focuses the button, which fireEvent.click alone doesn't.
const reopen = async () => {
  const button = toggleButton("Read the Agreement You Were Sent");
  button.focus();
  await act(async () => { fireEvent.click(button); });
};
const sentTextCalls = () => api.get.mock.calls.filter(([url]) => url.endsWith("/sent-text")).length;
const answer = copy => api.get.mockImplementation(url => {
  if (url === "/owner-portal/documents") return Promise.resolve({ data: { documents: [doc], live_signing_enabled: false } });
  return typeof copy === "function" ? copy() : Promise.resolve({ data: copy });
});

test("reopening checks again whether it is current, and the copy sent is still what is shown", async () => {
  await open({ ...COPY, current_version: 3, newer_version_since_sent: false, copy_status: "sent" });
  expect(screen.getByText(CURRENT)).toBeInTheDocument();
  await hide();
  let arrive;
  answer(() => new Promise(resolve => { arrive = resolve; }));
  await reopen();
  expect(sentTextCalls()).toBe(2);
  expect(screen.getByText("Checking whether this is the current version…")).toHaveAttribute("role", "status");
  expect(screen.queryByText(CURRENT)).toBeNull();
  expect(screen.getByLabelText("Agreement text").textContent).toBe(COPY.text);
  await act(async () => { arrive({ data: { ...COPY, current_version: 4, newer_version_since_sent: true, copy_status: "sent" } }); });
  expect(screen.getByText(CHANGED)).toHaveAttribute("role", "status");
  expect(screen.queryByText(CURRENT)).toBeNull();
  expect(screen.getByLabelText("Agreement text").textContent).toBe(COPY.text);
  expect(toggleButton("Hide the Agreement You Were Sent")).toHaveFocus();
});

// Their own copy's status can change while the page stays open (the agreement completes): each check says it anew.
test("a check on reopening tells them anew whether the copy sent is the one they signed", async () => {
  await open({ ...COPY, current_version: 4, newer_version_since_sent: true, copy_status: "sent" });
  expect(screen.getByText(CHANGED)).toHaveAttribute("role", "status");
  await hide();
  answer({ ...COPY, current_version: 4, newer_version_since_sent: true, copy_status: "completed" });
  await reopen();
  expect(screen.getByText("A newer version of this agreement has been issued since your copy was sent. Your copy is version 3; "
    + "the current version is 4. The copy you were sent is the one you signed. Ask the sender if you need the current one."))
    .toHaveAttribute("role", "status");
  expect(screen.queryByText(CHANGED)).toBeNull();
});

test("a check on reopening that fails says it couldn't be checked, never the earlier answer", async () => {
  await open({ ...COPY, current_version: 3, newer_version_since_sent: false, copy_status: "sent" });
  await hide();
  answer(() => Promise.reject(new Error("Network Error")));
  await reopen();
  expect(screen.getByText(UNKNOWN)).toHaveAttribute("role", "status");
  expect(screen.queryByText(CURRENT)).toBeNull();
  expect(screen.getByLabelText("Agreement text").textContent).toBe(COPY.text);
  expect(screen.queryByRole("alert")).toBeNull();
});

test("switched off (no notice in the answer) reopening reads nothing again", async () => {
  await open(COPY);
  await hide();
  await reopen();
  expect(sentTextCalls()).toBe(1);
  expect(screen.getByLabelText("Agreement text").textContent).toBe(COPY.text);
});

test("a check that finds a different copy than the one shown doesn't describe the one shown", async () => {
  await open({ ...COPY, current_version: 3, newer_version_since_sent: false, copy_status: "sent" });
  await hide();
  answer({ ...COPY, sha256: "b".repeat(64), version: 4, text: "Boarding agreement\n1. Board is due on the 5th.\n",
    current_version: 4, newer_version_since_sent: false, copy_status: "sent" });
  await reopen();
  expect(screen.getByText(UNKNOWN)).toHaveAttribute("role", "status");
  expect(screen.queryByText(CURRENT)).toBeNull();
  expect(screen.getByLabelText("Agreement text").textContent).toBe(COPY.text);
  expect(screen.getByRole("heading", { name: "Version 3, as Sent to You on date(2026-11-10T12:00:00Z)" })).toBeInTheDocument();
  expect(screen.getByText("a".repeat(64))).toBeInTheDocument();
  expect(screen.queryByText("b".repeat(64))).toBeNull();
});

test("only the latest check counts when two overlap", async () => {
  await open({ ...COPY, current_version: 3, newer_version_since_sent: false, copy_status: "sent" });
  const pending = [];
  answer(() => new Promise(resolve => { pending.push(resolve); }));
  await hide();
  await reopen();
  await hide();
  await reopen();
  expect(pending).toHaveLength(2);
  // The older check answering first neither ends the checking nor shows its answer.
  await act(async () => { pending[0]({ data: { ...COPY, current_version: 3, newer_version_since_sent: false, copy_status: "sent" } }); });
  expect(screen.getByText("Checking whether this is the current version…")).toHaveAttribute("role", "status");
  expect(screen.queryByText(CURRENT)).toBeNull();
  await act(async () => { pending[1]({ data: { ...COPY, current_version: 4, newer_version_since_sent: true, copy_status: "sent" } }); });
  expect(screen.getByText(CHANGED)).toHaveAttribute("role", "status");
  expect(screen.queryByText(CURRENT)).toBeNull();
});

// The lead (#1701 comment 7667143793): `"newer_version_since_sent" in copy` throws when a 200 answer is not an object.
// Such an answer is a failed read, said as one, and the rest of the page stays; reopening never throws either.
test.each([["text", "<!doctype html><title>Sign in</title>"], ["a number", 7], ["a list", [COPY]]])(
  "an answer that is %s, not the copy, is a failed read and never breaks the page", async (_what, body) => {
    await open(body);
    expect(screen.getByRole("alert")).toHaveTextContent("Couldn't load the agreement text. Try again.");
    expect(screen.queryByRole("heading", { name: /as Sent to You/ })).toBeNull();
    expect(screen.queryByRole("status")).toBeNull();
    const toggle = screen.getByRole("button", { name: "Hide the Agreement You Were Sent" });
    await act(async () => { fireEvent.click(toggle); });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Read the Agreement You Were Sent" })); });
    expect(screen.getByRole("alert")).toHaveTextContent("Couldn't load the agreement text. Try again.");
    expect(screen.getByText("Agreement r1")).toBeInTheDocument();
  });
