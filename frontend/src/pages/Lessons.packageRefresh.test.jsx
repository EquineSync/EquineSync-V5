import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

let mockActor;
let mockGuardLeave;
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => mockActor?.barn_id },
  fmtDate: value => value, fmtTime: value => value, track: jest.fn(),
}));
jest.mock("../components/ScheduleChangeProposalPanel", () => () => null);
jest.mock("../components/QuickAddSheet", () => () => null);
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({
  ready: true, status: "ready", preserve: jest.fn().mockResolvedValue(true),
  complete: jest.fn().mockResolvedValue(true), guardLeave: next => mockGuardLeave(next),
}) }));

import { api } from "../lib/api";
import Lessons from "./Lessons";
import TrainerPackagesPanel from "../components/TrainerPackagesPanel";

const originalLesson = { id: "l1", rider_id: "r1", rider_name: "Synthetic rider", trainer_id: "t1",
  start_time: "2026-10-19T10:00:00", duration_min: 45, completed: false, status: "scheduled" };
const purchase = (id = "p1", remaining = 4) => ({ id, package_name: "Synthetic " + id, price: 100,
  status: "active", lesson_credits_total: 4, lesson_credits_remaining: remaining, stripe_payment_intent_id: "pi_synthetic" });
let lessons, purchases, purchaseGet;
const deferred = () => { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; };
const mountLessons = () => render(<MemoryRouter><Lessons /></MemoryRouter>);
const sale = (id = "p1") => within(screen.getByTestId("trainer-package-sale-" + id));
const credit = (n, total = 4) => new RegExp(n + "\\s*/\\s*" + total + " credits left");

beforeEach(() => {
  jest.clearAllMocks();
  mockGuardLeave = jest.fn(next => next());
  mockActor = { id: "t1", barn_id: "b1", role: "trainer", minor_status: "adult" };
  lessons = [{ ...originalLesson }]; purchases = [purchase(), purchase("p2")];
  purchaseGet = () => Promise.resolve({ data: purchases });
  api.get.mockImplementation((url, config) => {
    if (url.startsWith("/editor-sources/")) return Promise.resolve({ data: { source_version: "current-source", review: [] } });
    if (url === "/lessons") return Promise.resolve({ data: lessons });
    if (url === "/riders") return Promise.resolve({ data: [{ id: "r1", full_name: "Synthetic rider", minor_status: "adult" }] });
    if (url === "/trainer/package-purchases") return purchaseGet(config);
    if (url.includes("/refund-preview")) return Promise.resolve({ data: { refund_cents: 2000, proceeds_refunded_cents: 2000, disclosure: "Synthetic preview only" } });
    return Promise.resolve({ data: [] });
  });
  api.post.mockImplementation(async (url, body) => {
    const action = url.endsWith("/reopen") ? "reopen" : "complete";
    lessons = [{ ...originalLesson, completed: action === "complete", completion_state: { delivery: action === "complete" ? "recorded" : "not_recorded", allocation: action === "complete" ? "used" : "not_used" } }];
    purchases = [purchase("p1", action === "complete" ? 3 : 4), purchase("p2")];
    return { data: { request_id: body.request_id, adapter: "lesson_completion", action, state: "completed", result: { id: "l1", ok: true } } };
  });
});

test("completion refreshes authoritative balances for both purchases while preserving mounted inputs", async () => {
  mountLessons();
  expect(await saleAfterLoad()).toHaveTextContent(credit(4));
  await userEvent.click(screen.getByTestId("trainer-package-new"));
  fireEvent.change(screen.getByTestId("trainer-package-name"), { target: { value: "Retained package input" } });
  fireEvent.change(screen.getByTestId("trainer-package-description"), { target: { value: "Private description still being written" } });
  await userEvent.click(screen.getByTestId("trainer-package-refund-p1"));
  fireEvent.change(screen.getByTestId("trainer-package-refund-credits-p1"), { target: { value: "2" } });
  fireEvent.change(screen.getByTestId("trainer-package-refund-reason-p1"), { target: { value: "Private refund reason" } });
  await userEvent.click(await screen.findByTestId("lesson-complete-l1"));
  await screen.findByText("done");
  await waitFor(() => expect(sale().getByText(credit(3))).toBeVisible());
  expect(sale("p2").getByText(credit(4))).toBeVisible();
  expect(screen.getByTestId("trainer-package-name")).toHaveValue("Retained package input");
  expect(screen.getByTestId("trainer-package-description")).toHaveValue("Private description still being written");
  expect(screen.getByTestId("trainer-package-refund-reason-p1")).toHaveValue("Private refund reason");
  expect(screen.getByTestId("trainer-package-refund-credits-p1")).toHaveValue("2");
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.get.mock.calls.filter(([url]) => url === "/trainer/package-purchases").length).toBeGreaterThan(1);
  for (const [, config] of api.get.mock.calls.filter(([url]) => url === "/trainer/package-purchases")) expect(config).toMatchObject({ _expectedUser: "t1", _expectedBarn: "b1" });
});

async function saleAfterLoad() { return screen.findByTestId("trainer-package-sale-p1"); }

test("undo refreshes the restored count without a reload or another POST", async () => {
  lessons = [{ ...originalLesson, completed: true, completion_state: { delivery: "recorded", allocation: "used" } }];
  purchases = [purchase("p1", 3), purchase("p2")];
  mountLessons(); expect(await saleAfterLoad()).toHaveTextContent(credit(3));
  await userEvent.click(await screen.findByTestId("lesson-reopen-l1"));
  await screen.findByText("scheduled");
  await waitFor(() => expect(sale().getByText(credit(4))).toBeVisible());
  expect(sale("p2").getByText(credit(4))).toBeVisible();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("failed balance refresh hides old counts and refund action, retains inputs, and retries only GET", async () => {
  mountLessons(); await saleAfterLoad();
  await userEvent.click(screen.getByTestId("trainer-package-new"));
  fireEvent.change(screen.getByTestId("trainer-package-name"), { target: { value: "Do not reset" } });
  await userEvent.click(screen.getByTestId("trainer-package-refund-p1"));
  fireEvent.change(screen.getByTestId("trainer-package-refund-reason-p1"), { target: { value: "Retain privately" } });
  purchaseGet = () => Promise.reject(new Error("Synthetic purchase read failure"));
  await userEvent.click(await screen.findByTestId("lesson-complete-l1"));
  await screen.findByText("done");
  await screen.findByText(/Package balances are unavailable/);
  expect(screen.queryByText(credit(4))).not.toBeInTheDocument();
  expect(screen.queryByText(credit(3))).not.toBeInTheDocument();
  expect(screen.queryByTestId("trainer-package-refund-p1")).not.toBeInTheDocument();
  expect(screen.getByTestId("trainer-package-refund-submit-p1")).toBeDisabled();
  expect(screen.getByTestId("trainer-package-name")).toHaveValue("Do not reset");
  expect(screen.getByTestId("trainer-package-refund-reason-p1")).toHaveValue("Retain privately");
  expect(screen.getByTestId("trainer-package-refund-reason-p1")).toBeEnabled();
  fireEvent.change(screen.getByTestId("trainer-package-refund-reason-p1"), { target: { value: "Still editable while balance is unavailable" } });
  purchaseGet = () => Promise.resolve({ data: purchases });
  await userEvent.click(screen.getByRole("button", { name: "Refresh package balances" }));
  await waitFor(() => expect(sale().getByText(credit(3))).toBeVisible());
  expect(screen.getByTestId("trainer-package-refund-reason-p1")).toHaveValue("Still editable while balance is unavailable");
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("overlapping purchase reads ignore a late older balance and invalidate displayed counts immediately", async () => {
  const view = render(<TrainerPackagesPanel purchaseRefreshVersion={0} />);
  await saleAfterLoad();
  const old = deferred(); purchaseGet = () => old.promise;
  view.rerender(<TrainerPackagesPanel purchaseRefreshVersion={1} />);
  expect(screen.queryByText(credit(4))).not.toBeInTheDocument();
  await screen.findByText(/Refreshing package balances/);
  purchaseGet = () => Promise.resolve({ data: [purchase("p1", 2)] });
  view.rerender(<TrainerPackagesPanel purchaseRefreshVersion={2} />);
  await waitFor(() => expect(sale().getByText(credit(2))).toBeVisible());
  await act(async () => { old.resolve({ data: [purchase("p1", 3)] }); });
  expect(sale().getByText(credit(2))).toBeVisible();
  expect(screen.queryByText(credit(3))).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("a late purchase response cannot refill a changed actor or facility", async () => {
  const view = render(<TrainerPackagesPanel purchaseRefreshVersion={0} />);
  await saleAfterLoad(); const old = deferred(); purchaseGet = () => old.promise;
  view.rerender(<TrainerPackagesPanel purchaseRefreshVersion={1} />);
  await screen.findByText(/Refreshing package balances/);
  mockActor = { id: "t2", barn_id: "b2", role: "trainer" };
  view.rerender(<TrainerPackagesPanel purchaseRefreshVersion={1} />);
  await screen.findByText(/Protected package inputs are locked/);
  await act(async () => { old.resolve({ data: [purchase("private-old-actor", 1)] }); });
  expect(screen.queryByText("Synthetic private-old-actor")).not.toBeInTheDocument();
  expect(screen.queryByTestId("trainer-package-sale-p1")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("verified receipt reconciliation refreshes counts without replaying an uncertain completion", async () => {
  let command;
  api.post.mockImplementation(async (url, body) => { command = body; throw new Error("Synthetic lost result"); });
  mountLessons(); await saleAfterLoad();
  await userEvent.click(await screen.findByTestId("lesson-complete-l1"));
  await screen.findByText(/Result not confirmed/);
  lessons = [{ ...originalLesson, completed: true, completion_state: { delivery: "recorded", allocation: "used" } }];
  purchases = [purchase("p1", 3), purchase("p2")];
  const originalGet = api.get.getMockImplementation();
  api.get.mockImplementation((url, config) => url.startsWith("/editor-commands/lesson_completion/complete/")
    ? Promise.resolve({ data: { request_id: command.request_id, adapter: "lesson_completion", action: "complete", state: "completed", result: { ok: true, id: "l1" } } })
    : originalGet(url, config));
  await userEvent.click(screen.getByRole("button", { name: "Refresh status" }));
  await screen.findByText("done");
  await waitFor(() => expect(sale().getByText(credit(3))).toBeVisible());
  expect(api.post).toHaveBeenCalledTimes(1);
});

test.each(["missing", "held", "depleted"])("refresh keeps refund inputs if its purchase becomes %s, without retaining refund authority", async state => {
  const view = render(<TrainerPackagesPanel purchaseRefreshVersion={0} />);
  await saleAfterLoad(); await userEvent.click(screen.getByTestId("trainer-package-refund-p1"));
  fireEvent.change(screen.getByTestId("trainer-package-refund-reason-p1"), { target: { value: "Retain after source change" } });
  await screen.findByTestId("trainer-package-refund-preview-p1");
  purchaseGet = () => Promise.resolve({ data: state === "missing" ? [] : [{ ...purchase("p1", state === "depleted" ? 0 : 4),
    status: state === "depleted" ? "depleted" : "active", ...(state === "held" ? { financial_projection: { hold: "review_required" } } : {}) }] });
  view.rerender(<TrainerPackagesPanel purchaseRefreshVersion={1} />);
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === "/trainer/package-purchases")).toHaveLength(2));
  await screen.findByText(/refund eligibility needs review/);
  expect(screen.getByTestId("trainer-package-refund-reason-p1")).toHaveValue("Retain after source change");
  expect(screen.getByTestId("trainer-package-refund-submit-p1")).toBeDisabled();
  expect(screen.queryByTestId("trainer-package-refund-preview-p1")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("late old read cannot restore balances after the latest refresh fails", async () => {
  const view = render(<TrainerPackagesPanel purchaseRefreshVersion={0} />); await saleAfterLoad();
  const old = deferred(); purchaseGet = () => old.promise;
  view.rerender(<TrainerPackagesPanel purchaseRefreshVersion={1} />);
  await screen.findByText(/Refreshing package balances/);
  purchaseGet = () => Promise.reject(new Error("Latest read unavailable"));
  view.rerender(<TrainerPackagesPanel purchaseRefreshVersion={2} />);
  await screen.findByText(/Package balances are unavailable/);
  await act(async () => { old.resolve({ data: [purchase("p1", 3)] }); });
  expect(screen.getByText(/Package balances are unavailable/)).toBeVisible();
  expect(screen.queryByText(credit(3))).not.toBeInTheDocument();
  expect(screen.queryByText(credit(4))).not.toBeInTheDocument();
});

test("a late completed command cannot trigger purchase refresh in the new actor workspace", async () => {
  const pending = deferred(); api.post.mockImplementation(() => pending.promise);
  const view = mountLessons(); await saleAfterLoad();
  await userEvent.click(await screen.findByTestId("lesson-complete-l1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1)); const body = api.post.mock.calls[0][1];
  mockActor = { id: "t2", barn_id: "b2", role: "trainer" };
  lessons = [{ ...originalLesson, id: "l2", rider_name: "Current actor rider" }]; purchases = [purchase("current-actor", 2)];
  view.rerender(<MemoryRouter><Lessons /></MemoryRouter>);
  await screen.findByTestId("trainer-package-sale-current-actor");
  const currentReads = () => api.get.mock.calls.filter(([url, config]) => url === "/trainer/package-purchases" && config?._expectedUser === "t2").length;
  const before = currentReads();
  await act(async () => { pending.resolve({ data: { request_id: body.request_id, adapter: "lesson_completion", action: "complete", state: "completed", result: { id: "l1", ok: true } } }); });
  expect(currentReads()).toBe(before);
  expect(screen.getByText("Current actor rider")).toBeVisible();
  expect(within(screen.getByTestId("trainer-package-sale-current-actor")).getByText(credit(2))).toBeVisible();
  expect(screen.queryByText("done")).not.toBeInTheDocument(); expect(api.post).toHaveBeenCalledTimes(1);
});


test("an open refund retains its subject and inputs until guarded Cancel, holding other purchase selection", async () => {
  const view = render(<TrainerPackagesPanel purchaseRefreshVersion={0} />);
  await saleAfterLoad();
  await userEvent.click(screen.getByTestId("trainer-package-refund-p1"));
  fireEvent.change(screen.getByTestId("trainer-package-refund-credits-p1"), { target: { value: "2" } });
  fireEvent.change(screen.getByTestId("trainer-package-refund-reason-p1"), { target: { value: "Keep this private refund draft" } });
  expect(screen.getByTestId("trainer-package-refund-p2")).toBeDisabled();
  await userEvent.click(screen.getByTestId("trainer-package-refund-p2"));
  expect(screen.getByTestId("trainer-package-refund-reason-p1")).toHaveValue("Keep this private refund draft");
  expect(screen.queryByTestId("trainer-package-refund-sheet-p2")).not.toBeInTheDocument();
  expect(screen.queryByText("Protected refund inputs are locked.")).not.toBeInTheDocument();
  expect(screen.getByText(/Finish or cancel the current refund before opening another/)).toBeVisible();
  purchaseGet = () => Promise.resolve({ data: [purchase("p1", 3), purchase("p2")] });
  view.rerender(<TrainerPackagesPanel purchaseRefreshVersion={1} />);
  await waitFor(() => expect(sale().getByText(credit(3))).toBeVisible());
  expect(screen.getByTestId("trainer-package-refund-p2")).toBeDisabled();
  expect(screen.getByTestId("trainer-package-refund-credits-p1")).toHaveValue("2");
  expect(screen.getByTestId("trainer-package-refund-reason-p1")).toHaveValue("Keep this private refund draft");
  expect(api.post).not.toHaveBeenCalled();
});

test("a declined guarded Cancel retains the refund; an approved Cancel permits a fresh purchase identity", async () => {
  render(<TrainerPackagesPanel purchaseRefreshVersion={0} />);
  await saleAfterLoad(); await userEvent.click(screen.getByTestId("trainer-package-refund-p1"));
  fireEvent.change(screen.getByTestId("trainer-package-refund-reason-p1"), { target: { value: "Do not copy into another purchase" } });
  mockGuardLeave.mockImplementation(() => false);
  await userEvent.click(within(screen.getByTestId("trainer-package-refund-sheet-p1")).getByRole("button", { name: "Cancel" }));
  expect(mockGuardLeave).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId("trainer-package-refund-reason-p1")).toHaveValue("Do not copy into another purchase");
  expect(screen.getByTestId("trainer-package-refund-p2")).toBeDisabled();
  mockGuardLeave.mockImplementation(next => next());
  await userEvent.click(within(screen.getByTestId("trainer-package-refund-sheet-p1")).getByRole("button", { name: "Cancel" }));
  expect(screen.queryByTestId("trainer-package-refund-sheet-p1")).not.toBeInTheDocument();
  await userEvent.click(screen.getByTestId("trainer-package-refund-p2"));
  expect(await screen.findByTestId("trainer-package-refund-reason-p2")).toBeEnabled();
  expect(screen.getByTestId("trainer-package-refund-reason-p2")).toHaveValue("");
  expect(screen.getByTestId("trainer-package-refund-credits-p2")).toHaveValue("4");
  expect(screen.queryByText("Protected refund inputs are locked.")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});
