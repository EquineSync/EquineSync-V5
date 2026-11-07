// FF-07-R009: a ledger share opens in the app, signed in, and shows what the server gives it.
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "v1", role: "veterinarian" } }) }));
jest.mock("../components/BackLink", () => () => null);
import { api } from "../lib/api";
import GrantedLedgerView from "./GrantedLedgerView";

const mount = (path = "/horses/h1/ledger-view?grant_id=g1") => render(
  <MemoryRouter initialEntries={[path]}><Routes><Route path="/horses/:horseId/ledger-view" element={<GrantedLedgerView />} /></Routes></MemoryRouter>);

const VIEW = { horse_id: "h1", preview: false, identity: { name: "Bella" }, generated_at: "2026-11-07",
  material_records_notice: "Information material to a buyer cannot be hidden.", redactions_applied: ["owner_identity", "billing_identity"],
  care_profile: { handling_behavior: { notes: "bites when girthed" } },
  health: { medications: [{ id: "m1", name: "Bute", dosage: "1 g", frequency: "daily" }], vet_records: [], allergies: ["penicillin"] },
  farrier_history: [{ id: "f1", service_type: "Trim", date: "2026-10-01" }],
  daily_checks: Array.from({ length: 20 }, (_, i) => ({ id: `dc${i}`, check_type: "hoof_check", status: "ok", checked_at: "2026-11-01" })),
  alerts: [{ id: "a1", alert_type: "missed_medication", severity: "high", status: "open", last_seen_at: "2026-11-06" }],
  sections: { daily_checks: { shown: 20, truncated: true, cap: 20 }, alerts: { shown: 1, truncated: false, cap: 50 } } };

test("it reads the share signed in, through the app, and shows each section it was given", async () => {
  api.get.mockResolvedValue({ data: VIEW });
  mount();
  expect(await screen.findByRole("heading", { name: "Bella" })).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith("/horses/h1/ledger-view", { params: { grant_id: "g1" } });
  expect(screen.getByTestId("ledger-view-medications")).toHaveTextContent("Bute · 1 g · daily");
  expect(screen.getByTestId("ledger-view-farrier-history")).toHaveTextContent("Trim · 2026-10-01");
  // Every material section is shown, an empty one says so, as the no-hide rule says they're always part of a share.
  expect(screen.getByTestId("ledger-view-vet-records")).toHaveTextContent("None recorded.");
  expect(screen.getByTestId("ledger-view-care-profile")).toHaveTextContent("Handling behavior: bites when girthed");
  expect(screen.getByTestId("ledger-view-allergies")).toHaveTextContent("Penicillin");
  expect(screen.getByTestId("ledger-view-notice")).toHaveTextContent("Hidden in this share: Owner identity, Billing and insurance identity.");
  expect(screen.getByTestId("ledger-view-open-alerts")).toHaveTextContent("Missed medication · 2026-11-06High · Open");
  expect(screen.getByTestId("ledger-view-daily-checks")).toHaveTextContent("Hoof check");
  expect(screen.getByTestId("ledger-view-daily-checks-truncated")).toHaveTextContent("Showing the latest 20. Older records aren't included here.");
  expect(screen.queryByTestId("ledger-view-open-alerts-truncated")).toBeNull();
  expect(screen.queryByTestId("ledger-view-preview")).toBeNull();
});

test("a preview says it's what the recipient sees", async () => {
  api.get.mockResolvedValue({ data: { ...VIEW, preview: true, redactions_applied: [] } });
  mount();
  expect(await screen.findByTestId("ledger-view-preview")).toBeInTheDocument();
  expect(screen.getByTestId("ledger-view-notice")).toHaveTextContent("Nothing is hidden in this share.");
});

test("a preview of a share that has ended says the recipient no longer sees it", async () => {
  api.get.mockResolvedValue({ data: { ...VIEW, preview: true, share_ended: true } });
  mount();
  expect(await screen.findByTestId("ledger-view-preview")).toHaveTextContent("This share has ended");
});

test("a share that ended or isn't theirs shows the safe unavailable state, with no records", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  mount();
  expect(await screen.findByTestId("ledger-view-unavailable")).toBeInTheDocument();
  expect(screen.queryByText("Bella")).toBeNull();
});

test("a read that fails for another reason says so and can be tried again", async () => {
  api.get.mockRejectedValueOnce(new Error("Network Error")).mockResolvedValueOnce({ data: VIEW });
  mount();
  expect(await screen.findByTestId("ledger-view-failed")).toHaveTextContent("couldn't be loaded");
  fireEvent.click(screen.getByText("Try again"));
  expect(await screen.findByRole("heading", { name: "Bella" })).toBeInTheDocument();
});
