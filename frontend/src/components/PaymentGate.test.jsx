// Founder, 10 Nov 2026: a self-serve horse owner who has not paid reaches billing and settings only.
import React from "react";
import { render, renderHook, screen } from "@testing-library/react";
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

// Lead, 13 Nov 2026: a person stuck at payment must be able to ask for help; the API answers support tickets already.
test("support stays reachable while payment is required", () => {
  useAuth.mockReturnValue({ user: { id: "o", role: "horse_owner", payment_required: true } });
  at("/support");
  expect(screen.getByText("Dashboard")).toBeInTheDocument();
});

test("a page that only starts like an open one is still sent to billing", () => {
  useAuth.mockReturnValue({ user: { id: "o", role: "horse_owner", payment_required: true } });
  at("/supporters");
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
