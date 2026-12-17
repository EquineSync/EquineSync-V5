// The lead on #1700 (17 Dec 2026, 7809720224): a restored Decline box names the horse of the request it restores, taken
// from the request in the loaded list, never the horse picked on the page. A restored request no longer on the list says
// so, keeps the words typed for it, and leaves Decline off.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s, track: jest.fn(), activeBarn:{get:()=>"barn"} }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../components/Logo", () => ({ Logo: () => null }));
jest.mock("../components/CuratedTimeline", () => () => null);
jest.mock("../components/OwnerDigestCard", () => () => null);
jest.mock("../components/OwnerUpdatesFeed", () => () => null);
jest.mock("../components/OwnerBillingCard", () => () => null);
jest.mock("../components/TrainerPackagesShop", () => () => null);
jest.mock("../components/OwnerUpcomingCard", () => () => null);
jest.mock("../components/LeaseeGrantsPanel", () => ({ MyLeaseeAccessCard: () => null }));
jest.mock("../components/HorseLedgerAccessPanel", () => ({ MyLedgerAccessCard: () => null }));
jest.mock("../components/onboarding/OperationalRecoveryStatus",()=>()=>null);
// The decision editor restores its private draft once, as useWorkspaceEditor does through useProtectedDraft.
let mockRestored = null;
jest.mock("../hooks/useWorkspaceEditor", () => {
  const ReactModule = require("react");
  return (options) => {
    ReactModule.useEffect(() => {
      if (options.adapter === "service_decision_portal" && mockRestored) { options.setForm(mockRestored); options.onRestore?.(); }
    }, []);
    return { disabled: false, busy: false, sourceError: null, execute: jest.fn(async () => null), guardLeave: (action) => action() };
  };
});

import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import OwnerPortal from "./OwnerPortal";

const bella = { id: "sr2", type: "farrier", status: "pending", horse_id: "h2", horse_name: "Bella", created_at: "2026-12-01T10:00:00Z" };

beforeEach(() => {
  jest.clearAllMocks();
  useAuth.mockReturnValue({ user: { id: "m1", barn_id: "barn", role: "barn_manager", full_name: "Morgan" } });
  api.get.mockImplementation((url) => {
    if (url.startsWith("/editor-sources/")) return Promise.resolve({ data: { source_version: "sr-source" } });
    if (url === "/horses") return Promise.resolve({ data: [{ id: "h1", name: "Comet" }, { id: "h2", name: "Bella" }] });
    if (url === "/service-requests") return Promise.resolve({ data: [bella] });
    if (url === "/arena-schedule-share") return Promise.reject({ response: { status: 403 } });
    return Promise.resolve({ data: [] });
  });
});

test("a restored Decline box names the horse of the request it restores, not the horse picked on the page", async () => {
  mockRestored = { target_id: "sr2", reason: "Booked elsewhere" };
  render(<MemoryRouter><OwnerPortal /></MemoryRouter>);
  const modal = await screen.findByTestId("decline-modal");
  await waitFor(() => expect(modal).toHaveTextContent("Bella · farrier"));
  expect(modal).not.toHaveTextContent("Comet");
  expect(screen.getByTestId("decline-reason-input")).toHaveValue("Booked elsewhere");
  expect(screen.getByTestId("decline-confirm-btn")).toBeEnabled();
});

test("a restored request no longer on the list says so, keeps its words, and leaves Decline off", async () => {
  mockRestored = { target_id: "sr_gone", reason: "Kept words" };
  render(<MemoryRouter><OwnerPortal /></MemoryRouter>);
  const modal = await screen.findByTestId("decline-modal");
  await waitFor(() => expect(modal).toHaveTextContent("This request is no longer on your list"));
  expect(modal).not.toHaveTextContent("Comet");
  expect(screen.getByTestId("decline-reason-input")).toHaveValue("Kept words");
  expect(screen.getByTestId("decline-confirm-btn")).toBeDisabled();
});
