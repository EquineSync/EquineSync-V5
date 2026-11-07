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
  material_records_notice: "Information material to a buyer cannot be hidden.", redactions_applied: ["billing"],
  health: { medications: [{ id: "m1", name: "Bute", dosage: "1 g", frequency: "daily" }], vet_records: [] },
  farrier_history: [{ id: "f1", service_type: "Trim", date: "2026-10-01" }] };

test("it reads the share signed in, through the app, and shows each section it was given", async () => {
  api.get.mockResolvedValue({ data: VIEW });
  mount();
  expect(await screen.findByRole("heading", { name: "Bella" })).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith("/horses/h1/ledger-view", { params: { grant_id: "g1" } });
  expect(screen.getByTestId("ledger-view-medications")).toHaveTextContent("Bute · 1 g · daily");
  expect(screen.getByTestId("ledger-view-farrier-history")).toHaveTextContent("Trim · 2026-10-01");
  expect(screen.queryByTestId("ledger-view-vet-records")).toBeNull();
  expect(screen.getByTestId("ledger-view-notice")).toHaveTextContent("Hidden in this share: billing.");
  expect(screen.queryByTestId("ledger-view-preview")).toBeNull();
});

test("a preview says it's what the recipient sees", async () => {
  api.get.mockResolvedValue({ data: { ...VIEW, preview: true, redactions_applied: [] } });
  mount();
  expect(await screen.findByTestId("ledger-view-preview")).toBeInTheDocument();
  expect(screen.getByTestId("ledger-view-notice")).toHaveTextContent("Nothing is hidden in this share.");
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
