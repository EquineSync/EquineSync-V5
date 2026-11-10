// Founder, 10 Nov 2026: a self-serve horse owner who has not paid reaches billing and settings only.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import PaymentGate from "./PaymentGate";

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

test("anyone else reaches the page as before", () => {
  useAuth.mockReturnValue({ user: { id: "o", role: "horse_owner", payment_required: false } });
  at("/dashboard/owner");
  expect(screen.getByText("Dashboard")).toBeInTheDocument();
});
