// FF-01-R006 (R006-1c), the lead (24 Nov 2026): a decision's own answer feeds the card's read.
// - 401: the signed-out state at once; the rows are cleared and no read is started.
// - 403: the rows are removed at once and the card reads again; what shows is what that read says.
// - 404: that one row is dropped at once and the card reads again; the other rows stay until the read answers.
// - Anything else (409, 422, 5xx, no response): the row stays with its error and no read is started, as before.
// A test that says a row is gone after an answer first shows it there just before: each request is held open and
// ended by hand.
import React from "react";
import { act, render, screen, fireEvent, waitFor, within } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDateTime: (s) => s }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));

import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import SyncConflictsCard from "./SyncConflictsCard";

const BARN_ZONE = "Pacific/Kiritimati";
const first = { id: "sc_1", kind: "medication_log", item_label: "Bute", differences: ["notes"], queued_at: "2026-09-22T07:00:00Z", incoming_written_id: null };
const second = { ...first, id: "sc_2", item_label: "Banamine" };
const third = { ...first, id: "sc_3", item_label: "Wormer" };
const NOT_YOURS = "Only barn management can decide this.";
const refusal = { response: { status: 403, data: { detail: NOT_YOURS } } };

// A request held open until the test ends it.
const held = () => {
  const request = {};
  request.promise = new Promise((resolve, reject) => { request.answer = resolve; request.fail = reject; });
  return request;
};

// A read no test expects stays out for ever, so a read too many fails a test on its count of reads, never on a crash.
const NEVER = new Promise(() => {});

// Two rows shown and a decision on the first sent, not yet answered. `next` is the read that follows it, if one starts.
const showTwoAndDecide = async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  const decision = held();
  const next = held();
  api.get.mockReturnValue(NEVER);
  api.get.mockResolvedValueOnce({ data: { items: [first, second], count: 2 } }).mockReturnValueOnce(next.promise);
  api.post.mockReturnValueOnce(decision.promise);
  const view = render(<SyncConflictsCard timezone={BARN_ZONE} />);
  fireEvent.click(await screen.findByTestId("sync-conflict-keep-sc_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/sync-conflicts/sc_1/resolve", { decision: "keep_existing" }));
  expect(screen.getByTestId("sync-conflict-sc_1")).toBeInTheDocument();
  expect(screen.getByTestId("sync-conflict-sc_2")).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(1);
  return { decision, next, view };
};

const noRows = () => {
  expect(screen.queryByTestId("sync-conflict-sc_1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflict-sc_2")).not.toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflict-sc_3")).not.toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflicts-count")).not.toBeInTheDocument();
};

// 401.
test("a decision that answers 401 says to sign in again at once: the rows are cleared and no read is started", async () => {
  const { decision } = await showTwoAndDecide();
  expect(screen.queryByTestId("sync-conflicts-read-signed-out")).not.toBeInTheDocument();

  await act(async () => { decision.fail({ response: { status: 401, data: { detail: "Not authenticated" } } }); });

  expect(screen.getByTestId("sync-conflicts-read-signed-out")).toHaveTextContent("Sign in again to see this.");
  noRows();
  expect(screen.getByTestId("sync-conflicts-card")).not.toHaveTextContent("These field notes arrived");
  // The sign-in line is what is said: the decision's own message is not shown beside it.
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(screen.queryByText("Not authenticated")).not.toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflicts-stale")).not.toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflicts-checked")).not.toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(1);
});

// A decision's answer is newer than every read already out: none of them changes what its 401 said.
test.each([
  ["answers", (read) => read.answer({ data: { items: [second, third], count: 2 } })],
  ["fails", (read) => read.fail({ response: { status: 500 } })],
  ["is refused", (read) => read.fail({ response: { status: 403 } })],
])("after a decision's 401, an older read that then %s changes nothing: the sign-in line stays, with no rows", async (_what, end) => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  const older = held();
  const decision = held();
  api.get.mockReturnValue(NEVER);
  api.get.mockResolvedValueOnce({ data: { items: [first, second, third], count: 3 } }).mockReturnValueOnce(older.promise);
  api.post.mockResolvedValueOnce({ data: { status: "resolved" } }).mockReturnValueOnce(decision.promise);
  render(<SyncConflictsCard />);
  fireEvent.click(await screen.findByTestId("sync-conflict-keep-sc_1"));
  // The read after the first decision is out before the second decision is sent.
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  fireEvent.click(screen.getByTestId("sync-conflict-keep-sc_2"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(screen.getByTestId("sync-conflict-sc_2")).toBeInTheDocument();
  expect(screen.getByTestId("sync-conflict-sc_3")).toBeInTheDocument();

  await act(async () => { decision.fail({ response: { status: 401 } }); });
  expect(screen.getByTestId("sync-conflicts-read-signed-out")).toBeInTheDocument();
  noRows();

  await act(async () => { end(older); });
  expect(screen.getByTestId("sync-conflicts-read-signed-out")).toHaveTextContent("Sign in again to see this.");
  noRows();
  expect(screen.queryByTestId("sync-conflicts-read-failed")).not.toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflicts-stale")).not.toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(2);
});

// 403.
test("a decision that answers 403 removes the rows at once and reads again; an answer shows the fresh rows, with the decision's message", async () => {
  const { decision, next } = await showTwoAndDecide();

  await act(async () => { decision.fail(refusal); });
  // Removed at once. While the read is out the card draws nothing, as every card does while loading.
  noRows();
  expect(screen.queryByTestId("sync-conflicts-card")).not.toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(2);

  await act(async () => { next.answer({ data: { items: [first, third], count: 2 } }); });
  // What shows is what that read says: its rows, not the ones removed.
  expect(screen.getByTestId("sync-conflict-sc_1")).toBeInTheDocument();
  expect(screen.getByTestId("sync-conflict-sc_3")).toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflict-sc_2")).not.toBeInTheDocument();
  expect(screen.getByTestId("sync-conflicts-count")).toHaveTextContent("2");
  expect(screen.getByRole("alert")).toHaveTextContent(NOT_YOURS);
  expect(screen.getByTestId("sync-conflicts-checked")).toBeInTheDocument();
});

test.each([403, 404])("a decision that answers 403, then a read that is refused (%s): the card hides", async (status) => {
  const { decision, next, view } = await showTwoAndDecide();

  await act(async () => { decision.fail(refusal); });
  noRows();
  expect(api.get).toHaveBeenCalledTimes(2);

  await act(async () => { next.fail({ response: { status } }); });
  expect(view.container).toBeEmptyDOMElement();
});

test("a decision that answers 403, then a read that fails: 'could not be loaded' with Try again and no rows, and the decision's message", async () => {
  const { decision, next } = await showTwoAndDecide();

  await act(async () => { decision.fail(refusal); });
  noRows();
  expect(api.get).toHaveBeenCalledTimes(2);

  await act(async () => { next.fail({ response: { status: 500 } }); });
  const failed = screen.getByTestId("sync-conflicts-read-failed");
  expect(failed).toHaveTextContent("Held writes could not be loaded. Check your connection before assuming there are none.");
  expect(within(failed).getByRole("button", { name: "Try again" })).toBeInTheDocument();
  noRows();
  expect(screen.queryByTestId("sync-conflicts-stale")).not.toBeInTheDocument();
  expect(screen.getByTestId("sync-conflicts-card")).not.toHaveTextContent("These field notes arrived");
  expect(screen.getByText(NOT_YOURS)).toBeInTheDocument();
});

test("a decision that answers 403, then a read that answers 401: the sign-in line, with no rows", async () => {
  const { decision, next } = await showTwoAndDecide();

  await act(async () => { decision.fail(refusal); });
  noRows();
  expect(screen.queryByTestId("sync-conflicts-read-signed-out")).not.toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(2);

  await act(async () => { next.fail({ response: { status: 401 } }); });
  expect(screen.getByTestId("sync-conflicts-read-signed-out")).toHaveTextContent("Sign in again to see this.");
  noRows();
  expect(screen.queryByText(NOT_YOURS)).not.toBeInTheDocument();
});

// "What shows is what that read says": a read that was already out when the 403 arrived is not that read.
test("after a decision's 403, an older read's 401 is not what shows: the card waits for the read the 403 started", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  const older = held();
  const decision = held();
  const next = held();
  api.get.mockReturnValue(NEVER);
  api.get.mockResolvedValueOnce({ data: { items: [first, second, third], count: 3 } })
    .mockReturnValueOnce(older.promise).mockReturnValueOnce(next.promise);
  api.post.mockResolvedValueOnce({ data: { status: "resolved" } }).mockReturnValueOnce(decision.promise);
  const view = render(<SyncConflictsCard />);
  fireEvent.click(await screen.findByTestId("sync-conflict-keep-sc_1"));
  // The read after the first decision is out before the second decision is sent.
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  fireEvent.click(screen.getByTestId("sync-conflict-keep-sc_2"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(screen.getByTestId("sync-conflict-sc_3")).toBeInTheDocument();

  await act(async () => { decision.fail(refusal); });
  noRows();
  expect(api.get).toHaveBeenCalledTimes(3);

  await act(async () => { older.fail({ response: { status: 401 } }); });
  expect(view.container).toBeEmptyDOMElement();

  await act(async () => { next.fail({ response: { status: 500 } }); });
  expect(screen.getByTestId("sync-conflicts-read-failed")).toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflicts-read-signed-out")).not.toBeInTheDocument();
  noRows();
});

// FF-01-R006 (R006-1c-2), the lead (24 Nov 2026), on CodeRabbit's retained note on #1715: "It goes on the 1c-2 list as
// one line and one test." A decision's 403 leaves a signed-out card signed-out while its read is out; it still starts
// the read, and a plain failure of that read never replaces the sign-in line.
test("two decisions out, the first answers 401 and the second 403: the sign-in line stays while the 403's read is out, and when that read fails", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  const firstDecision = held();
  const secondDecision = held();
  const next = held();
  api.get.mockReturnValue(NEVER);
  api.get.mockResolvedValueOnce({ data: { items: [first, second, third], count: 3 } }).mockReturnValueOnce(next.promise);
  api.post.mockReturnValueOnce(firstDecision.promise).mockReturnValueOnce(secondDecision.promise);
  render(<SyncConflictsCard timezone={BARN_ZONE} />);
  fireEvent.click(await screen.findByTestId("sync-conflict-keep-sc_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  fireEvent.click(screen.getByTestId("sync-conflict-keep-sc_2"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  // Both decisions are out: every row is still shown and no read has been started.
  expect(screen.getByTestId("sync-conflict-sc_1")).toBeInTheDocument();
  expect(screen.getByTestId("sync-conflict-sc_2")).toBeInTheDocument();
  expect(screen.getByTestId("sync-conflict-sc_3")).toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflicts-read-signed-out")).not.toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(1);

  await act(async () => { firstDecision.fail({ response: { status: 401 } }); });
  expect(screen.getByTestId("sync-conflicts-read-signed-out")).toHaveTextContent("Sign in again to see this.");
  noRows();
  expect(api.get).toHaveBeenCalledTimes(1);

  await act(async () => { secondDecision.fail(refusal); });
  // The 403 still starts its read. While that read is out, the sign-in line is still what the card says.
  expect(api.get).toHaveBeenCalledTimes(2);
  expect(screen.getByTestId("sync-conflicts-read-signed-out")).toHaveTextContent("Sign in again to see this.");
  noRows();

  await act(async () => { next.fail({ response: { status: 500 } }); });
  expect(screen.getByTestId("sync-conflicts-read-signed-out")).toHaveTextContent("Sign in again to see this.");
  expect(screen.queryByTestId("sync-conflicts-read-failed")).not.toBeInTheDocument();
  expect(screen.getByTestId("sync-conflicts-card")).not.toHaveTextContent("could not be loaded");
  expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflicts-stale")).not.toBeInTheDocument();
  noRows();
  expect(api.get).toHaveBeenCalledTimes(2);
});

// 404.
test("a decision that answers 404 drops that one row at once and reads again; the other row stays until the read answers", async () => {
  const { decision, next } = await showTwoAndDecide();

  await act(async () => { decision.fail({ response: { status: 404, data: { detail: "Held write not found." } } }); });
  expect(screen.queryByTestId("sync-conflict-sc_1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflict-keep-sc_1")).not.toBeInTheDocument();
  // The read is out, and the other row is still shown.
  expect(api.get).toHaveBeenCalledTimes(2);
  expect(screen.getByTestId("sync-conflict-sc_2")).toBeInTheDocument();
  expect(screen.getByTestId("sync-conflicts-count")).toHaveTextContent("1");
  expect(screen.getByRole("alert")).toHaveTextContent("Held write not found.");

  await act(async () => { next.answer({ data: { items: [third], count: 1 } }); });
  expect(screen.getByTestId("sync-conflict-sc_3")).toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflict-sc_2")).not.toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflict-sc_1")).not.toBeInTheDocument();
});

test("a decision that answers 404, then a read that fails: the other row stays, with the time it is from and Try again", async () => {
  const { decision, next } = await showTwoAndDecide();

  await act(async () => { decision.fail({ response: { status: 404 } }); });
  expect(screen.queryByTestId("sync-conflict-sc_1")).not.toBeInTheDocument();
  expect(screen.getByTestId("sync-conflict-sc_2")).toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflicts-stale")).not.toBeInTheDocument();

  await act(async () => { next.fail({ response: { status: 500 } }); });
  const stale = screen.getByTestId("sync-conflicts-stale");
  expect(stale).toHaveTextContent(/Not refreshed since .*(GMT\+14|Kiritimati)/);
  expect(within(stale).getByRole("button", { name: "Try again" })).toBeInTheDocument();
  expect(screen.getByTestId("sync-conflict-sc_2")).toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflict-sc_1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflicts-read-failed")).not.toBeInTheDocument();
});

// The shared read's own rule: what is kept from the last horse neither reads nor writes. A decision made on the last
// horse says nothing about the next horse's rows, whatever it answers.
test.each([401, 403, 404])("a decision on the last horse that answers %s leaves the next horse's rows as they are", async (status) => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  const decision = held();
  const nextHorse = held();
  api.get.mockImplementation((_path, config) => (config?.params?.horse_id === "h2" ? nextHorse.promise
    : Promise.resolve({ data: { items: [first], count: 1 } })));
  api.post.mockReturnValueOnce(decision.promise);
  const view = render(<SyncConflictsCard horseId="h1" />);
  fireEvent.click(await screen.findByTestId("sync-conflict-keep-sc_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  view.rerender(<SyncConflictsCard horseId="h2" />);
  await act(async () => { nextHorse.answer({ data: { items: [second, third], count: 2 } }); });
  expect(screen.getByTestId("sync-conflict-sc_2")).toBeInTheDocument();
  expect(screen.getByTestId("sync-conflict-sc_3")).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(2);

  await act(async () => { decision.fail({ response: { status } }); });

  expect(screen.getByTestId("sync-conflict-sc_2")).toBeInTheDocument();
  expect(screen.getByTestId("sync-conflict-sc_3")).toBeInTheDocument();
  expect(screen.getByTestId("sync-conflicts-count")).toHaveTextContent("2");
  expect(screen.queryByTestId("sync-conflicts-read-signed-out")).not.toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(2);
});

// Anything else: unchanged.
test.each([
  ["a 409", { response: { status: 409, data: { detail: "Already decided elsewhere." } } }, "Already decided elsewhere."],
  ["a 422", { response: { status: 422, data: { detail: { message: "Choose what to keep." } } } }, "Choose what to keep."],
  ["a 500", { response: { status: 500 } }, "Could not resolve."],
  ["no response", new Error("Network Error"), "Could not resolve."],
])("a decision that fails with %s keeps every row, with its error, and starts no read", async (_what, failure, message) => {
  const { decision } = await showTwoAndDecide();

  await act(async () => { decision.fail(failure); });

  expect(screen.getByRole("alert")).toHaveTextContent(message);
  expect(screen.getByTestId("sync-conflict-sc_1")).toBeInTheDocument();
  expect(screen.getByTestId("sync-conflict-keep-sc_1")).toBeEnabled();
  expect(screen.getByTestId("sync-conflict-sc_2")).toBeInTheDocument();
  expect(screen.getByTestId("sync-conflicts-count")).toHaveTextContent("2");
  expect(screen.queryByTestId("sync-conflicts-read-signed-out")).not.toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(1);
});
