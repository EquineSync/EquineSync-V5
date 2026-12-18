// Founder, 10 Nov 2026: a self-serve horse owner who has not paid reaches billing and settings only.
import React from "react";
import { act, render, renderHook, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import PaymentGate, { useRefreshWhenPaid } from "./PaymentGate";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));

const at = (path) => render(
  <MemoryRouter initialEntries={[path]}>
    <Routes>
      <Route path="/billing/subscription" element={<div>Billing page</div>} />
      <Route path="*" element={<PaymentGate><div>Dashboard</div></PaymentGate>} />
    </Routes>
  </MemoryRouter>,
);

test("an owner who must pay first is sent from the dashboard to billing", () => {
  useAuth.mockReturnValue({ user: { id: "o", role: "horse_owner", payment_required: true } });
  at("/dashboard/owner");
  expect(screen.getByText("Billing page")).toBeInTheDocument();
  expect(screen.queryByText("Dashboard")).not.toBeInTheDocument();
});

test("settings stay reachable while payment is required", () => {
  useAuth.mockReturnValue({ user: { id: "o", role: "horse_owner", payment_required: true } });
  at("/settings");
  expect(screen.getByText("Dashboard")).toBeInTheDocument();
});

test("a page that only starts like an open one is still sent to billing", () => {
  useAuth.mockReturnValue({ user: { id: "o", role: "horse_owner", payment_required: true } });
  at("/settings-of-another-kind");
  expect(screen.getByText("Billing page")).toBeInTheDocument();
});

test("anyone else reaches the page as before", () => {
  useAuth.mockReturnValue({ user: { id: "o", role: "horse_owner", payment_required: false } });
  at("/dashboard/owner");
  expect(screen.getByText("Dashboard")).toBeInTheDocument();
});

test("the checkout return page stays reachable while payment is required", () => {
  useAuth.mockReturnValue({ user: { id: "o", role: "horse_owner", payment_required: true } });
  at("/billing/success?session_id=cs_test_1");
  expect(screen.getByText("Dashboard")).toBeInTheDocument();
});

test("a billing screen that reads a plan in force re-reads the account so the gate opens", () => {
  const refreshMe = jest.fn();
  useAuth.mockReturnValue({ user: { id: "o", payment_required: true }, refreshMe });
  const { rerender } = renderHook(({ status }) => useRefreshWhenPaid(status), { initialProps: { status: undefined } });
  rerender({ status: "incomplete" });
  expect(refreshMe).not.toHaveBeenCalled();
  rerender({ status: "trialing" });
  expect(refreshMe).toHaveBeenCalledTimes(1);
});

// Free period slice 1b's carried fault (#2036, CodeRabbit; the lead: a fault the customer sees at the moment they
// pay): a workspace read-only after its free period has payment_required false, so it was never re-read after paying,
// and its banner and the barn-plan note stayed until a reload. The free period's own row still reads "active" after
// its end (its end is not yet asked on the plan's read), so the paid plan that replaces it arrives as "active" too:
// the row changing is what says it was paid (the independent review of this fix).
const ENDED_FREE_PERIOD = { plan_tier_code: "starter_barn", status: "active", created_at: "2026-12-14T12:00:00Z",
  updated_at: "2026-12-14T12:00:00Z" };
const PAID_PLAN = { plan_tier_code: "starter_barn", status: "active", created_at: "2027-03-02T09:00:00Z",
  updated_at: "2027-03-02T09:00:00Z" };

test("a workspace read-only after its free period is re-read once a paid plan replaces the free period's row", () => {
  const refreshMe = jest.fn();
  useAuth.mockReturnValue({ user: { id: "o", payment_required: false, free_period_read_only: true }, refreshMe });
  const { rerender } = renderHook(({ row }) => useRefreshWhenPaid(row?.status, row),
    { initialProps: { row: ENDED_FREE_PERIOD } });
  const before = refreshMe.mock.calls.length;
  rerender({ row: { ...ENDED_FREE_PERIOD } });   // the same row read again, as a poll reads it: nothing new
  expect(refreshMe).toHaveBeenCalledTimes(before);
  rerender({ row: PAID_PLAN });
  expect(refreshMe).toHaveBeenCalledTimes(before + 1);
});

// CodeRabbit on #2089: the paid row can arrive while the first re-read is still out. Two reads at once, and the first
// to answer changes the session's version, so AuthContext.refreshMe drops the other's answer: when the first (begun
// before the payment) answered first, the paid read was dropped and the banner stayed. The reads now go one at a time,
// and a row that changes meanwhile asks for one more read once the first has answered.
test("a paid row that arrives while the first re-read is out is read again once that read answers", async () => {
  const answers = [];
  const refreshMe = jest.fn(() => new Promise((resolve) => answers.push(resolve)));
  useAuth.mockReturnValue({ user: { id: "o", payment_required: false, free_period_read_only: true }, refreshMe });
  const { rerender } = renderHook(({ row }) => useRefreshWhenPaid(row?.status, row),
    { initialProps: { row: ENDED_FREE_PERIOD } });
  expect(refreshMe).toHaveBeenCalledTimes(1);
  rerender({ row: PAID_PLAN });
  expect(refreshMe).toHaveBeenCalledTimes(1);   // not a second read beside the first
  await act(async () => { answers[0](null); });
  expect(refreshMe).toHaveBeenCalledTimes(2);   // the paid row's read, after the first answered
  await act(async () => { answers[1](null); });
  expect(refreshMe).toHaveBeenCalledTimes(2);
});

// The independent review of PR C: in React's StrictMode (the app's, frontend/src/index.js) an effect is mounted,
// unmounted and mounted again; a flag the unmount cleared and nothing set again kept the queued read from ever being
// made, so the banner stayed in development.
test("in StrictMode the paid row's read is still made once the first read answers", async () => {
  const answers = [];
  const refreshMe = jest.fn(() => new Promise((resolve) => answers.push(resolve)));
  useAuth.mockReturnValue({ user: { id: "o", payment_required: false, free_period_read_only: true }, refreshMe });
  const { rerender } = renderHook(({ row }) => useRefreshWhenPaid(row?.status, row),
    { initialProps: { row: ENDED_FREE_PERIOD }, wrapper: React.StrictMode });
  const first = refreshMe.mock.calls.length;
  rerender({ row: PAID_PLAN });
  await act(async () => { answers.forEach((answer) => answer(null)); });
  expect(refreshMe.mock.calls.length).toBeGreaterThan(first);   // the paid row's read was made
});

test("an account that need not pay is not re-read", () => {
  const refreshMe = jest.fn();
  useAuth.mockReturnValue({ user: { id: "o", payment_required: false }, refreshMe });
  renderHook(() => useRefreshWhenPaid("active"));
  expect(refreshMe).not.toHaveBeenCalled();
});

test("the page to delete your account stays reachable while payment is required", () => {
  useAuth.mockReturnValue({ user: { id: "o", role: "horse_owner", payment_required: true } });
  at("/settings/your-data");
  expect(screen.getByText("Dashboard")).toBeInTheDocument();
});

// Founder 21h, 14 Nov 2026 ("let them pay"): bills already sent are owed to someone else, so they can be paid first.
test("my bills and a bill's own page stay reachable while payment is required", () => {
  useAuth.mockReturnValue({ user: { id: "o", role: "horse_owner", payment_required: true } });
  for (const path of ["/my-bills", "/my-bills?payment=checking", "/billing/provider-invoices/inv_1?paid=1",
    "/billing/invoices/inv_1?paid=1"]) {
    const { unmount } = at(path);
    expect(screen.getByText("Dashboard")).toBeInTheDocument();
    unmount();
  }
});

test("buying a trainer package is still sent to billing while payment is required", () => {
  useAuth.mockReturnValue({ user: { id: "o", role: "horse_owner", payment_required: true } });
  at("/billing/trainer-packages/tpp_1");
  expect(screen.getByText("Billing page")).toBeInTheDocument();
});
