// FF-01-R006 (R006-1c), the lead (24 Nov 2026): a resolve's own answer feeds the card's read.
// - 401: the signed-out state at once; the rows are cleared, nothing is toasted and no read is started.
// - 403: the rows are removed at once and the card reads again; what shows is what that read says.
// - 404: that one row is dropped at once and the card reads again; the other rows stay until the read answers.
// - Anything else (409, 422, 5xx, no response): the server's message is toasted and the card reads again, as before.
// A test that says a row is gone after an answer first shows it there just before: each request is held open and
// ended by hand.
import React from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDateTime: () => "3 Nov 09:00" }));
jest.mock("./CareWatch", () => ({ restrictionText: () => "" }));
import { api } from "../lib/api";
import { toast } from "sonner";
import RehabReviewItems from "./RehabReviewItems";

const BARN_ZONE = "Pacific/Kiritimati";
const first = { id: "crf_1", task_title: "Walk Comet", reasons: ["minutes_over_task_limit"],
  recorded_by_name: "Gus", created_at: "2026-11-03T09:00:00Z", check: { total_minutes: 25 } };
const second = { ...first, id: "crf_2", task_title: "Trot Comet" };
const third = { ...first, id: "crf_3", task_title: "Hand-graze Comet" };
const NOT_YOURS = "Only a lead can resolve this.";
const refusal = { response: { status: 403, data: { detail: NOT_YOURS } } };

// A request held open until the test ends it.
const held = () => {
  const request = {};
  request.promise = new Promise((resolve, reject) => { request.answer = resolve; request.fail = reject; });
  return request;
};

// A read no test expects stays out for ever, so a read too many fails a test on its count of reads, never on a crash.
const NEVER = new Promise(() => {});

// Two rows shown and a resolve of the first sent, not yet answered. `next` is the read that follows it, if one starts.
const showTwoAndResolve = async (props = {}) => {
  const decision = held();
  const next = held();
  api.get.mockReturnValue(NEVER);
  api.get.mockResolvedValueOnce({ data: { items: [first, second] } }).mockReturnValueOnce(next.promise);
  api.post.mockReturnValueOnce(decision.promise);
  const view = render(<RehabReviewItems timezone={BARN_ZONE} {...props} />);
  await userEvent.click(await screen.findByTestId("rehab-review-open-crf_1"));
  await userEvent.type(screen.getByTestId("rehab-review-note-crf_1"), "Spoke to Gus");
  await userEvent.click(screen.getByTestId("rehab-review-resolve-crf_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/care/rehab-flags/crf_1/resolve", { note: "Spoke to Gus" }));
  expect(screen.getByTestId("rehab-review-item-crf_1")).toBeInTheDocument();
  expect(screen.getByTestId("rehab-review-item-crf_2")).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(1);
  return { decision, next, view };
};

const noRows = () => {
  expect(screen.queryByTestId("rehab-review-item-crf_1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("rehab-review-item-crf_2")).not.toBeInTheDocument();
  expect(screen.queryByTestId("rehab-review-item-crf_3")).not.toBeInTheDocument();
};

// 401.
test("a resolve that answers 401 says to sign in again at once: the rows are cleared, nothing is toasted and no read is started", async () => {
  const onAvailable = jest.fn();
  const { decision } = await showTwoAndResolve({ onAvailable });
  expect(screen.queryByTestId("rehab-review-items-read-signed-out")).not.toBeInTheDocument();
  expect(onAvailable).toHaveBeenLastCalledWith(true);

  await act(async () => { decision.fail({ response: { status: 401, data: { detail: "Not authenticated" } } }); });

  expect(screen.getByTestId("rehab-review-items-read-signed-out")).toHaveTextContent("Sign in again to see this.");
  noRows();
  // The sign-in line is what is said: no toast beside it.
  expect(toast.error).not.toHaveBeenCalled();
  expect(screen.queryByTestId("rehab-review-items-stale")).not.toBeInTheDocument();
  expect(screen.queryByTestId("rehab-review-items-checked")).not.toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(1);
  // To the parent the lane reads as off, as after a read's 401.
  expect(onAvailable).toHaveBeenLastCalledWith(false);
});

// 403.
test("a resolve that answers 403 removes the rows at once and reads again; an answer shows the fresh rows, and the resolve's message is toasted", async () => {
  const { decision, next } = await showTwoAndResolve();

  await act(async () => { decision.fail(refusal); });
  // Removed at once. While the read is out the card draws nothing, as every card does while loading.
  noRows();
  expect(screen.queryByTestId("rehab-review-items")).not.toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(2);
  expect(toast.error).toHaveBeenCalledWith(NOT_YOURS);

  await act(async () => { next.answer({ data: { items: [first, third] } }); });
  // What shows is what that read says: its rows, not the ones removed.
  expect(screen.getByTestId("rehab-review-item-crf_1")).toBeInTheDocument();
  expect(screen.getByTestId("rehab-review-item-crf_3")).toBeInTheDocument();
  expect(screen.queryByTestId("rehab-review-item-crf_2")).not.toBeInTheDocument();
  expect(screen.getByTestId("rehab-review-items-checked")).toBeInTheDocument();
});

test.each([[403, true], [404, false]])(
  "a resolve that answers 403, then a read that is refused (%s): the card hides, and the lane reads as %p to the parent", async (status, on) => {
    const onAvailable = jest.fn();
    const { decision, next, view } = await showTwoAndResolve({ onAvailable });

    await act(async () => { decision.fail(refusal); });
    noRows();
    expect(api.get).toHaveBeenCalledTimes(2);

    await act(async () => { next.fail({ response: { status } }); });
    expect(view.container).toBeEmptyDOMElement();
    expect(onAvailable).toHaveBeenLastCalledWith(on);
  });

test("a resolve that answers 403, then a read that fails: 'could not be loaded' with Try again and no rows, and the resolve's message is toasted", async () => {
  const { decision, next } = await showTwoAndResolve();

  await act(async () => { decision.fail(refusal); });
  noRows();
  expect(api.get).toHaveBeenCalledTimes(2);

  await act(async () => { next.fail({ response: { status: 500 } }); });
  const failed = screen.getByTestId("rehab-review-items-read-failed");
  expect(failed).toHaveTextContent("Rehab sessions over their limits could not be loaded. Check your connection before assuming there are none.");
  expect(within(failed).getByRole("button", { name: "Try again" })).toBeInTheDocument();
  noRows();
  expect(screen.queryByTestId("rehab-review-items-stale")).not.toBeInTheDocument();
  expect(toast.error).toHaveBeenCalledTimes(1);
  expect(toast.error).toHaveBeenCalledWith(NOT_YOURS);
});

test("a resolve that answers 403, then a read that answers 401: the sign-in line, with no rows", async () => {
  const { decision, next } = await showTwoAndResolve();

  await act(async () => { decision.fail(refusal); });
  noRows();
  expect(screen.queryByTestId("rehab-review-items-read-signed-out")).not.toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(2);

  await act(async () => { next.fail({ response: { status: 401 } }); });
  expect(screen.getByTestId("rehab-review-items-read-signed-out")).toHaveTextContent("Sign in again to see this.");
  noRows();
});

// 404.
test("a resolve that answers 404 drops that one row at once and reads again; the other row stays until the read answers", async () => {
  const { decision, next } = await showTwoAndResolve();

  await act(async () => { decision.fail({ response: { status: 404, data: { detail: "Review item not found." } } }); });
  expect(screen.queryByTestId("rehab-review-item-crf_1")).not.toBeInTheDocument();
  // The read is out, and the other row is still shown.
  expect(api.get).toHaveBeenCalledTimes(2);
  expect(screen.getByTestId("rehab-review-item-crf_2")).toBeInTheDocument();
  expect(toast.error).toHaveBeenCalledWith("Review item not found.");

  await act(async () => { next.answer({ data: { items: [third] } }); });
  expect(screen.getByTestId("rehab-review-item-crf_3")).toBeInTheDocument();
  expect(screen.queryByTestId("rehab-review-item-crf_2")).not.toBeInTheDocument();
  expect(screen.queryByTestId("rehab-review-item-crf_1")).not.toBeInTheDocument();
});

test("a resolve that answers 404, then a read that fails: the other row stays, with the time it is from and Try again", async () => {
  const { decision, next } = await showTwoAndResolve();

  await act(async () => { decision.fail({ response: { status: 404 } }); });
  expect(screen.queryByTestId("rehab-review-item-crf_1")).not.toBeInTheDocument();
  expect(screen.getByTestId("rehab-review-item-crf_2")).toBeInTheDocument();
  expect(screen.queryByTestId("rehab-review-items-stale")).not.toBeInTheDocument();

  await act(async () => { next.fail({ response: { status: 500 } }); });
  const stale = screen.getByTestId("rehab-review-items-stale");
  expect(stale).toHaveTextContent(/Not refreshed since .*(GMT\+14|Kiritimati)/);
  expect(within(stale).getByRole("button", { name: "Try again" })).toBeInTheDocument();
  expect(screen.getByTestId("rehab-review-item-crf_2")).toBeInTheDocument();
  expect(screen.queryByTestId("rehab-review-item-crf_1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("rehab-review-items-read-failed")).not.toBeInTheDocument();
});

// The shared read's own rule: what is kept from the last horse neither reads nor writes. A resolve made on the last
// horse says nothing about the next horse's rows, whatever it answers. The card has not taken its answer up, so no
// sign-in line says a 401: the resolve's message is toasted, as every answer the card does not show is.
// One row on the first horse, a resolve of it sent and not yet answered; `nextHorse` is the next horse's read.
const resolveOnTheLastHorse = async () => {
  const decision = held();
  const nextHorse = held();
  api.get.mockImplementation((_path, config) => (config?.params?.horse_id === "h2" ? nextHorse.promise
    : Promise.resolve({ data: { items: [first] } })));
  api.post.mockReturnValueOnce(decision.promise);
  const view = render(<RehabReviewItems horseId="h1" />);
  await userEvent.click(await screen.findByTestId("rehab-review-open-crf_1"));
  await userEvent.type(screen.getByTestId("rehab-review-note-crf_1"), "Spoke to Gus");
  await userEvent.click(screen.getByTestId("rehab-review-resolve-crf_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/care/rehab-flags/crf_1/resolve", { note: "Spoke to Gus" }));
  return { decision, nextHorse, view };
};

test.each([
  ["a 401, with the server's message", { response: { status: 401, data: { detail: "Not authenticated" } } }, "Not authenticated"],
  ["a 401, with no message", { response: { status: 401 } }, "Could not resolve it"],
  ["a 403", refusal, NOT_YOURS],
  ["a 404", { response: { status: 404, data: { detail: "Review item not found." } } }, "Review item not found."],
])("a resolve on the last horse that answers %s is toasted, and leaves the next horse's rows as they are", async (_what, failure, message) => {
  const { decision, nextHorse, view } = await resolveOnTheLastHorse();
  view.rerender(<RehabReviewItems horseId="h2" />);
  await act(async () => { nextHorse.answer({ data: { items: [second, third] } }); });
  expect(screen.getByTestId("rehab-review-item-crf_2")).toBeInTheDocument();
  expect(screen.getByTestId("rehab-review-item-crf_3")).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(2);
  expect(toast.error).not.toHaveBeenCalled();

  await act(async () => { decision.fail(failure); });

  expect(toast.error).toHaveBeenCalledTimes(1);
  expect(toast.error).toHaveBeenCalledWith(message);
  expect(screen.getByTestId("rehab-review-item-crf_2")).toBeInTheDocument();
  expect(screen.getByTestId("rehab-review-item-crf_3")).toBeInTheDocument();
  expect(screen.queryByTestId("rehab-review-items-read-signed-out")).not.toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(2);
});

test("a resolve that answers 401 after the card has gone is toasted: no sign-in line is there to say it", async () => {
  const { decision, view } = await resolveOnTheLastHorse();
  view.unmount();
  expect(toast.error).not.toHaveBeenCalled();

  await act(async () => { decision.fail({ response: { status: 401, data: { detail: "Not authenticated" } } }); });

  expect(toast.error).toHaveBeenCalledTimes(1);
  expect(toast.error).toHaveBeenCalledWith("Not authenticated");
  expect(api.get).toHaveBeenCalledTimes(1);
});

// Anything else: unchanged.
test.each([
  ["a 409", { response: { status: 409, data: { detail: "This item was already resolved." } } }, "This item was already resolved."],
  ["a 422", { response: { status: 422, data: { detail: { message: "Say what was done." } } } }, "Say what was done."],
  ["a 500", { response: { status: 500 } }, "Could not resolve it"],
  ["no response", new Error("Network Error"), "Could not resolve it"],
])("a resolve that fails with %s toasts its message, keeps every row and reads again", async (_what, failure, message) => {
  const { decision } = await showTwoAndResolve();

  await act(async () => { decision.fail(failure); });

  expect(toast.error).toHaveBeenCalledTimes(1);
  expect(toast.error).toHaveBeenCalledWith(message);
  // The read that follows is out: both rows are still shown.
  expect(api.get).toHaveBeenCalledTimes(2);
  expect(screen.getByTestId("rehab-review-item-crf_1")).toBeInTheDocument();
  expect(screen.getByTestId("rehab-review-item-crf_2")).toBeInTheDocument();
  expect(screen.queryByTestId("rehab-review-items-read-signed-out")).not.toBeInTheDocument();
});
