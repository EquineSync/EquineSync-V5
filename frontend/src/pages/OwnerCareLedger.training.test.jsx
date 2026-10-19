import React from "react";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "owner", role: "horse_owner", barn_id: "barn" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => "barn" } }));
jest.mock("../components/LeaseeGrantsPanel", () => () => null);
jest.mock("../components/HorseLedgerAccessPanel", () => () => null);
jest.mock("../components/HorseDocumentsSection", () => () => null);
jest.mock("../components/EmergencyVetAuthorizationCard", () => () => null);
jest.mock("../components/StallRestPanel", () => () => null);
jest.mock("../components/CarePlanChangesPanel", () => () => null);
jest.mock("../components/ProviderDocumentsList", () => () => null);
jest.mock("../components/TrustWorkflowPanel", () => () => null);
jest.mock("../components/OwnerWellbeingPanel", () => () => null);
import OwnerCareLedger from "./OwnerCareLedger";
import { api, fmtDate, fmtDateTime } from "../lib/api";

const fixture = (training = {}) => ({ horse_id: "horse", summary_cards: [], visible_sections: {identity: {name: "Synthetic Juniper"}},
  recent_owner_requests: [], training_summary: { recent_training: [{id: "session", date: "2026-10-19", discipline: "Flatwork", exercises: "Recorded transitions", homework: "Reviewed homework", rating: 8, shared_at: "2026-10-19T18:00:00Z", ...training}] } });
const show = () => render(<MemoryRouter initialEntries={["/owner/horses/horse"]}><Routes><Route path="/owner/horses/:horseId" element={<OwnerCareLedger />} /></Routes></MemoryRouter>);
beforeEach(() => jest.clearAllMocks());

test("retained shared cancellation is prominent without removing its history or publishing private details", async () => {
  const cancelledAt = "2026-10-20T03:15:00+00:00";
  api.get.mockResolvedValue({data: fixture({cancelled: true, cancelled_at: cancelledAt, notes: "PRIVATE TRAINER NOTES", cancel_reason: "PRIVATE CANCELLATION REASON"})});
  show();
  const card = await screen.findByTestId("owner-training-log-session");
  expect(within(card).getByText("Cancelled", {exact:true})).toBeInTheDocument();
  const marker = within(card).getByTestId("owner-training-log-cancelled-session");
  expect(marker).toHaveTextContent(fmtDateTime(cancelledAt));
  expect(marker.querySelector("time")).toHaveAttribute("dateTime", cancelledAt);
  expect(card).toHaveTextContent("Recorded transitions");
  expect(card).toHaveTextContent("Reviewed homework");
  expect(card).toHaveTextContent("Rating 8/10");
  expect(card).toHaveTextContent("Shared by your trainer");
  expect(card).not.toHaveTextContent("PRIVATE");
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.queryByRole("button", {name:/unshare|cancel session|publish/i})).not.toBeInTheDocument();
});

test("a known cancellation without a recorded time shows the marker without inventing a timestamp", async () => {
  api.get.mockResolvedValue({data: fixture({cancelled:true})});show();
  const marker = await screen.findByTestId("owner-training-log-cancelled-session");
  expect(marker).toHaveTextContent(/^Cancelled$/);
  expect(marker.querySelector("time")).toBeNull();
});

test("a date-only historical cancellation is not given an invented clock time", async () => {
  api.get.mockResolvedValue({data: fixture({cancelled:true, cancelled_at:"2026-10-20"})});show();
  const marker = await screen.findByTestId("owner-training-log-cancelled-session");
  expect(marker).toHaveTextContent(`Cancelled · ${fmtDate("2026-10-20")}`);
  expect(marker).not.toHaveTextContent(/12:00|AM|PM/);
  expect(marker.querySelector("time")).toHaveAttribute("dateTime", "2026-10-20");
});

test.each([undefined, false, "true", "false"])("an unmarked legacy row (%s) is not newly labelled completed or cancelled", async cancelled => {
  api.get.mockResolvedValue({data: fixture({cancelled})});show();
  const card = await screen.findByTestId("owner-training-log-session");
  expect(within(card).queryByTestId("owner-training-log-cancelled-session")).not.toBeInTheDocument();
  expect(card).not.toHaveTextContent(/completed|cancelled/i);
  expect(card).toHaveTextContent("Recorded transitions");
});
