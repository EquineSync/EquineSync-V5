// FF-01-R006 (lead, 22 Nov 2026): a failed stall-rest or missed-care read is said on Today, never shown as "no horse on
// rest". Staff check before turnout; a list that could not be loaded must not look like an empty one.
let mockLock = null;   // the lock callback CareWatch gives useCareRead, so a test can lock mid-read
jest.mock("../hooks/useCareRead", () => ({ __esModule: true, default: (onLock) => { mockLock = onLock; return require("../lib/api").api.get; } }));
const mockCareExecute = jest.fn();
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: options => ({
  disabled: false, locked: false, pending: null, busy: false, recovery: { status: "inactive" }, requestConfig: {}, capture: () => () => true,
  guardLeave: action => action(), execute: async (action, data) => { const result = await mockCareExecute(action, data); if (result) await options.onSuccess?.(result.data, action); return result; }
}) }));
import React from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s, fmtTime: () => "" }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import CareWatch from "./CareWatch";

const MISS = { id: "m1", task_title: "Bute for Comet", horse_names: ["Comet"], scheduled_at: "2026-09-23", missed_at: "2026-09-23" };
const ORDER = { id: "o1", horse_id: "h1", horse_name: "Comet", reason: "Suspensory", restrictions: { turnout: "none" } };
const MISS2 = { id: "m2", task_title: "Hay for Dot", horse_names: ["Dot"], scheduled_at: "2026-09-23", missed_at: "2026-09-23" };
const failed = () => Promise.reject({ response: { status: 500, data: { detail: "boom" } } });
// What axios gives when there is no answer at all.
const offline = () => Promise.reject(Object.assign(new Error("Network Error"), { isAxiosError: true, request: {}, code: "ERR_NETWORK" }));
const refused = () => Promise.reject({ response: { status: 403, data: { detail: "Staff only" } } });
const never = () => new Promise(() => {});
const hold = () => { const d = {}; d.promise = new Promise((resolve, reject) => { d.resolve = resolve; d.reject = reject; }); d.next = () => d.promise; return d; };
const acknowledge = async (id) => {
  await userEvent.click(await screen.findByTestId(`care-miss-ack-${id}`));
  await userEvent.type(screen.getByTestId(`care-miss-reason-${id}`), "Short-staffed");
  await userEvent.type(screen.getByTestId(`care-miss-action-${id}`), "Given at 21:00");
  await userEvent.click(screen.getByTestId(`care-miss-confirm-${id}`));   // acknowledging reloads both lists
};
let answers;   // url -> answers in order; the last one repeats
beforeEach(() => {
  jest.clearAllMocks();
  mockCareExecute.mockResolvedValue({ data: { ok: true } });
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  answers = { "/care/missed": [{ misses: [] }], "/care/stall-rest": [{ orders: [] }] };
  api.get.mockImplementation((url) => {
    const queue = answers[url];
    const next = queue.length > 1 ? queue.shift() : queue[0];
    return typeof next === "function" ? next() : Promise.resolve({ data: next });
  });
});

test("a failed stall-rest read says so, with Try again, even when nothing was missed", async () => {
  answers["/care/stall-rest"] = [failed, { orders: [ORDER] }];
  render(<CareWatch />);
  const problem = await screen.findByTestId("care-stall-rest-failed");
  expect(problem).toHaveAttribute("role", "alert");
  expect(problem).toHaveTextContent("Stall rest could not be loaded. Check each horse's page before turnout; don't assume none is on rest.");
  await userEvent.click(within(problem).getByRole("button", { name: "Try again" }));
  expect(await screen.findByTestId("care-stall-rest-h1")).toHaveTextContent("Comet");
  expect(screen.queryByTestId("care-stall-rest-failed")).toBeNull();
});

test("a stall-rest read with no answer at all (offline) says so too", async () => {
  answers["/care/stall-rest"] = [offline];
  render(<CareWatch />);
  expect(await screen.findByTestId("care-stall-rest-failed")).toBeInTheDocument();
});

test("a failed missed-care read says so, and stall rest still shows", async () => {
  answers["/care/missed"] = [failed, { misses: [MISS] }];
  answers["/care/stall-rest"] = [{ orders: [ORDER] }];
  render(<CareWatch />);
  const problem = await screen.findByTestId("care-missed-failed");
  expect(problem).toHaveAttribute("role", "alert");
  expect(problem).toHaveTextContent("Missed care could not be loaded. Check your connection before assuming nothing was missed.");
  expect(screen.getByTestId("care-stall-rest-h1")).toBeInTheDocument();
  await userEvent.click(within(problem).getByRole("button", { name: "Try again" }));
  expect(await screen.findByTestId("care-miss-m1")).toBeInTheDocument();
  expect(screen.queryByTestId("care-missed-failed")).toBeNull();
});

test("a failed refresh keeps the horses on stall rest shown, and says the list may be out of date", async () => {
  answers["/care/missed"] = [{ misses: [MISS] }, { misses: [] }];
  answers["/care/stall-rest"] = [{ orders: [ORDER] }, failed];
  render(<CareWatch />);
  await acknowledge("m1");
  expect(await screen.findByTestId("care-stall-rest-stale")).toHaveTextContent("Stall rest could not be refreshed, so this list may be out of date. Check each horse's page before turnout.");
  expect(screen.getByTestId("care-stall-rest-h1")).toBeInTheDocument();
});

test("a failed missed-care refresh keeps the rest shown, stale, without the miss just acknowledged", async () => {
  answers["/care/missed"] = [{ misses: [MISS, MISS2] }, failed];
  render(<CareWatch />);
  await acknowledge("m1");
  expect(await screen.findByTestId("care-missed-stale")).toHaveTextContent("Missed care could not be refreshed, so this list may be out of date.");
  expect(screen.getByTestId("care-miss-m2")).toBeInTheDocument();
  expect(screen.queryByTestId("care-miss-m1")).toBeNull();   // it was acknowledged: never offered again
});

test("a refused refresh takes the horses away (the person is no longer staff here)", async () => {
  answers["/care/missed"] = [{ misses: [MISS] }, { misses: [] }];
  answers["/care/stall-rest"] = [{ orders: [ORDER] }, refused];
  const { container } = render(<CareWatch />);
  await acknowledge("m1");
  await waitFor(() => expect(container).toBeEmptyDOMElement());
});

test("a 404 is not a refusal from these routes: it says the read failed", async () => {
  answers["/care/stall-rest"] = [() => Promise.reject({ response: { status: 404 } })];
  render(<CareWatch />);
  expect(await screen.findByTestId("care-stall-rest-failed")).toBeInTheDocument();
});

test("an answer that is not a list is a failed read, never 'no horse on rest'", async () => {
  answers["/care/stall-rest"] = [{ message: "<html>" }];
  render(<CareWatch />);
  expect(await screen.findByTestId("care-stall-rest-failed")).toBeInTheDocument();
});

test("while the first stall-rest read is slow, it says it is checking", async () => {
  answers["/care/missed"] = [never];
  answers["/care/stall-rest"] = [never];
  render(<CareWatch />);
  expect(await screen.findByTestId("care-stall-rest-checking", {}, { timeout: 4000 })).toHaveTextContent("Checking which horses are on stall rest…");
  expect(screen.getByTestId("care-stall-rest-checking")).toHaveAttribute("role", "status");
});

test("a slow first read that then answers takes the checking line away", async () => {
  const empty = hold();
  answers["/care/stall-rest"] = [empty.next];
  const { container } = render(<CareWatch />);
  await screen.findByTestId("care-stall-rest-checking", {}, { timeout: 4000 });
  await act(async () => { empty.resolve({ data: { orders: [] } }); });
  expect(container).toBeEmptyDOMElement();   // nobody on rest, now known
});

test("a slow first read that finds a horse shows the horse, not the checking line", async () => {
  const some = hold();
  answers["/care/stall-rest"] = [some.next];
  render(<CareWatch />);
  await screen.findByTestId("care-stall-rest-checking", {}, { timeout: 4000 });
  await act(async () => { some.resolve({ data: { orders: [ORDER] } }); });
  expect(screen.getByTestId("care-stall-rest-h1")).toBeInTheDocument();
  expect(screen.queryByTestId("care-stall-rest-checking")).toBeNull();
});

test("both reads give up after 15 seconds, so a hung connection ends in the failure line", async () => {
  render(<CareWatch />);
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(api.get).toHaveBeenCalledWith("/care/stall-rest", expect.objectContaining({ timeout: 15000 }));
  expect(api.get).toHaveBeenCalledWith("/care/missed", expect.objectContaining({ timeout: 15000 }));
});

test("while Try again is in flight it says so and can't be pressed twice", async () => {
  answers["/care/stall-rest"] = [failed, never];
  render(<CareWatch />);
  const problem = await screen.findByTestId("care-stall-rest-failed");
  await userEvent.click(within(problem).getByRole("button", { name: "Try again" }));
  expect(within(screen.getByTestId("care-stall-rest-failed")).getByRole("button", { name: "Trying again…" })).toBeDisabled();
});

// Two reads overlap when a retry is still out and an Acknowledge reloads the lists.
const overlap = async (older, newer) => {
  answers["/care/missed"] = [{ misses: [MISS] }];
  answers["/care/stall-rest"] = [failed, older.next, newer.next];
  render(<CareWatch />);
  const problem = await screen.findByTestId("care-stall-rest-failed");
  await userEvent.click(within(problem).getByRole("button", { name: "Try again" }));   // the older read
  await acknowledge("m1");                                                               // the newer read
};

test("an older answer that lands after a newer one is ignored, in both directions", async () => {
  const older = hold(), newer = hold();
  await overlap(older, newer);
  await act(async () => { newer.resolve({ data: { orders: [ORDER] } }); });
  expect(await screen.findByTestId("care-stall-rest-h1")).toBeInTheDocument();
  await act(async () => { older.resolve({ data: { orders: [] } }); });   // an older "nobody": Comet stays
  expect(screen.getByTestId("care-stall-rest-h1")).toBeInTheDocument();
  expect(screen.queryByTestId("care-stall-rest-stale")).toBeNull();
});

test("an older failure that lands after a newer answer marks nothing stale", async () => {
  const older = hold(), newer = hold();
  await overlap(older, newer);
  await act(async () => { newer.resolve({ data: { orders: [ORDER] } }); });
  await act(async () => { older.reject({ response: { status: 500 } }); });
  expect(screen.getByTestId("care-stall-rest-h1")).toBeInTheDocument();
  expect(screen.queryByTestId("care-stall-rest-stale")).toBeNull();
  expect(screen.queryByTestId("care-stall-rest-failed")).toBeNull();
});

test("answers from before a context lock are ignored", async () => {
  const missed = hold(), rest = hold();
  answers["/care/missed"] = [missed.next];
  answers["/care/stall-rest"] = [rest.next];
  const { container } = render(<CareWatch />);
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  act(() => { mockLock(); });
  await act(async () => { missed.reject({ response: { status: 500 } }); rest.resolve({ data: { orders: [ORDER] } }); });
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 1700)); });   // past the "checking" delay too
  expect(container).toBeEmptyDOMElement();
});

test("someone the server refuses (not staff) still sees nothing", async () => {
  answers["/care/missed"] = [refused];
  answers["/care/stall-rest"] = [refused];
  const { container } = render(<CareWatch />);
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(container).toBeEmptyDOMElement();
});

test("two answers with nothing still show nothing", async () => {
  const { container } = render(<CareWatch />);
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(container).toBeEmptyDOMElement();
});
