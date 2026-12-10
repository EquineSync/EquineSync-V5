// The lead, 10 Nov 2026: access held after a horse changed owners is shown. Barn management sees why it waits
// ("waiting for the new owner to join"); each grantee sees their grant on hold and who can help, and reads nothing.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() },
                                 fmtDate: (s) => s, activeBarn: { get: () => "barn" } }));
jest.mock("../lib/uploads", () => ({ putToIntent: jest.fn() }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "mgr-1", role: "barn_manager", barn_id: "barn" } }) }));
jest.mock("./PrivacyNudge", () => () => null);
jest.mock("./CareEditorStatus", () => () => null);
jest.mock("../hooks/useCareEditor", () => () => {
  const { api } = require("../lib/api");
  return { read: api.get, execute: jest.fn(), disabled: false, busy: false, pending: false, locked: false,
           requestConfig: {}, guardLeave: (action) => action() };
});

import { api } from "../lib/api";
import LeasedHorseMedications from "./LeasedHorseMedications";
import LeaseeGrantsPanel from "./LeaseeGrantsPanel";
import HorseLedgerAccessPanel, { MyLedgerAccessCard } from "./HorseLedgerAccessPanel";

const NOTE = "On hold since the horse changed owners. The horse's new owner decides whether it continues, once they "
  + "join EquineSync. Ada Admin at the barn can help.";
const held = { id: "g1", status: "held_for_new_owner_review", grantee: { full_name: "Lee" }, created_at: "2026-11-01",
               history: [], held_waiting: "waiting for the new owner to join" };

beforeEach(() => jest.clearAllMocks());

test("a lessee sees their lease on hold and who can help, and no medication list for it", async () => {
  api.get.mockResolvedValue({ data: { items: [{ id: "g1", barn_id: "barn", horse_id: "h1", status: "held_for_new_owner_review",
    horse: { id: "h1", name: "Bella", barn_id: "barn" }, held_note: NOTE }] } });
  render(<MemoryRouter><LeasedHorseMedications /></MemoryRouter>);
  expect(await screen.findByTestId("held-lease-g1")).toHaveTextContent(`Bella: ${NOTE}`);
  expect(screen.queryByTestId("leased-horse-h1")).toBeNull();
  expect(api.get).not.toHaveBeenCalledWith("/horse-ledger/h1/lessee-medications");
});

test("a ledger grantee sees the grant on hold, without a way into the ledger", async () => {
  api.get.mockResolvedValue({ data: { items: [{ id: "g2", horse_id: "h1", horse: { name: "Bella" }, category_label: "Buyer",
    status: "held_for_new_owner_review", held_note: NOTE }] } });
  render(<MemoryRouter><MyLedgerAccessCard /></MemoryRouter>);
  expect(await screen.findByTestId("my-ledger-grant-held-g2")).toHaveTextContent(NOTE);
  expect(screen.queryByText("open ledger view")).toBeNull();
});

test("barn management sees a held lease and why it waits", async () => {
  api.get.mockResolvedValue({ data: { items: [held], people_shown: true, viewer_role: "barn_manager",
                                      active_lessee_user_ids: [] } });
  render(<LeaseeGrantsPanel horseId="h1" tone="light" />);
  expect(await screen.findByTestId("held-grant-g1"))
    .toHaveTextContent("Lee · on hold since the horse changed owners, waiting for the new owner to join.");
});

test("barn management sees held ledger access and why it waits", async () => {
  api.get.mockResolvedValue({ data: { items: [{ ...held, category: "provider", category_label: "Provider" }],
    viewer_role: "barn_manager", owner_controls: false, listing: { state: "not_listed" }, categories: [],
    redactions: [] } });
  render(<MemoryRouter><HorseLedgerAccessPanel horseId="h1" /></MemoryRouter>);
  expect(await screen.findByTestId("held-grant-g1")).toHaveTextContent("waiting for the new owner to join");
  // Keeping one leaves its issuer as it was, so the notes follow that person's standing (#1505).
  expect(screen.getByTestId("held-grants-notes-rule")).toHaveTextContent(
    "Keeping one of these leaves who gave it unchanged, so it carries the horse's provider visit notes only if that person still decides as the horse's owner.");
});

test("the owner portal's lease card shows a held lease as on hold, not as current access", async () => {
  const { MyLeaseeAccessCard } = require("./LeaseeGrantsPanel");
  api.get.mockResolvedValue({ data: { items: [{ id: "g3", horse_id: "h1", horse: { name: "Bella" },
    status: "held_for_new_owner_review", ends_at: null, held_note: NOTE }] } });
  render(<MyLeaseeAccessCard />);
  expect(await screen.findByTestId("my-leasee-held-g3")).toHaveTextContent(NOTE);
  expect(screen.getByTestId("my-leasee-grant-g3")).toHaveTextContent("on hold");
  expect(screen.getByTestId("my-leasee-grant-g3")).not.toHaveTextContent("open-ended");
});
