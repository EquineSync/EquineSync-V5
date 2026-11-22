// FF-01-R006 (lead, 22 Nov 2026): a failed stall-rest or missed-care read is said on Today, never shown as "no horse on
// rest". Staff check before turnout; a list that could not be loaded must not look like an empty one.
jest.mock("../hooks/useCareRead", () => ({ __esModule: true, default: () => require("../lib/api").api.get }));
const mockCareExecute = jest.fn();
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: options => ({
  disabled: false, locked: false, pending: null, busy: false, recovery: { status: "inactive" }, requestConfig: {}, capture: () => () => true,
  guardLeave: action => action(), execute: async (action, data) => { const result = await mockCareExecute(action, data); if (result) await options.onSuccess?.(result.data, action); return result; }
}) }));
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s, fmtTime: () => "" }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import CareWatch from "./CareWatch";

const MISS = { id: "m1", task_title: "Bute for Comet", horse_names: ["Comet"], scheduled_at: "2026-09-23", missed_at: "2026-09-23" };
const ORDER = { id: "o1", horse_id: "h1", horse_name: "Comet", reason: "Suspensory", restrictions: { turnout: "none" } };
const failed = () => Promise.reject({ response: { status: 500, data: { detail: "boom" } } });
const offline = () => Promise.reject(new Error("Network Error"));
const refused = () => Promise.reject({ response: { status: 403, data: { detail: "Staff only" } } });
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
  await userEvent.click(await screen.findByTestId("care-miss-ack-m1"));
  await userEvent.type(screen.getByTestId("care-miss-reason-m1"), "Short-staffed");
  await userEvent.type(screen.getByTestId("care-miss-action-m1"), "Given at 21:00");
  await userEvent.click(screen.getByTestId("care-miss-confirm-m1"));   // acknowledging reloads both lists
  expect(await screen.findByTestId("care-stall-rest-stale")).toHaveTextContent("Stall rest could not be refreshed, so this list may be out of date. Check each horse's page before turnout.");
  expect(screen.getByTestId("care-stall-rest-h1")).toBeInTheDocument();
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
