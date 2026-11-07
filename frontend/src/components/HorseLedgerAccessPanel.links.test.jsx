// FF-07-R009: "open ledger view" goes to the app's page, not the raw API address (no token, so a 401 page).
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "v1", role: "veterinarian" } }) }));
import { api } from "../lib/api";
import { MyLedgerAccessCard } from "./HorseLedgerAccessPanel";

test("the recipient's link opens the in-app ledger view", async () => {
  api.get.mockResolvedValue({ data: { items: [{ id: "g1", horse_id: "h1", horse: { name: "Bella" }, category_label: "Vet" }] } });
  render(<MemoryRouter><MyLedgerAccessCard /></MemoryRouter>);
  const link = await screen.findByText("open ledger view");
  expect(link).toHaveAttribute("href", "/horses/h1/ledger-view?grant_id=g1");
  expect(link).not.toHaveAttribute("target");
});
