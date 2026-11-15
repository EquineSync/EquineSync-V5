// The lead, 15 Nov 2026 (the move gap): rows the horse's previous barn wrote come to a manager here as stubs. One
// still in effect reads by the grantee's name and can be ended; an ended grant and a removal say what they were and
// when; the fence reads as a count and dates.
import React from "react";
import { render, screen, within } from "@testing-library/react";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => (s ? s.slice(0, 10) : s) }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "mgr-5", role: "barn_manager" } }) }));
jest.mock("./PrivacyNudge", () => () => null);
jest.mock("./CareEditorStatus", () => () => null);
jest.mock("../hooks/useCareEditor", () => () => {
  const { api } = require("../lib/api");
  return { read: api.get, execute: jest.fn(), disabled: false, busy: false, pending: false, locked: false,
           requestConfig: {}, guardLeave: (action) => action() };
});

import { api } from "../lib/api";
import HorseLedgerAccessPanel from "./HorseLedgerAccessPanel";

const listing = {
  viewer_role: "barn_manager", owner_controls: false, people_shown: true, listing: { state: "not_listed" },
  no_hide_rule: "x", categories: [], redactions: [],
  items: [
    { id: "g-live", status: "active", category: "provider", category_label: "Vet, farrier, or other provider",
      redactions: ["billing_identity"], redacted_fields: [], starts_at: "2026-11-01T00:00:00Z", ends_at: "2026-12-01T00:00:00Z",
      in_effect: true, grantee: { full_name: "Vic" }, written_elsewhere: true },
    { kind: "ledger_grant", status: "revoked", created_at: "2026-10-01T00:00:00Z", starts_at: "2026-10-01T00:00:00Z",
      ends_at: null, revoked_at: "2026-10-20T00:00:00Z", written_elsewhere: true },
  ],
  custodian_removals: [
    { kind: "custodian_removal", status: "approved", created_at: "2026-10-05T00:00:00Z", approved_at: "2026-10-06T00:00:00Z",
      effective_at: "2026-10-06T00:00:00Z", cancelled_at: null, undone_at: null, written_elsewhere: true },
  ],
  removed_custodian_user_ids: [],
  removed_elsewhere: { count: 1, dates: ["2026-10-06T00:00:00Z"] },
};

beforeEach(() => { jest.clearAllMocks(); api.get.mockResolvedValue({ data: listing }); });

test("a grant still in effect from the previous barn reads by name and can be ended", async () => {
  render(<HorseLedgerAccessPanel horseId="h1" />);
  const row = await screen.findByTestId("ledger-grant-elsewhere-g-live");
  expect(row).toHaveTextContent("Vic");
  expect(row).toHaveTextContent("given at a previous barn · until 2026-12-01 · redacted: billing identity");
  expect(within(row).getByTestId("ledger-grant-revoke-g-live")).toBeInTheDocument();
  expect(within(row).queryByText("preview")).toBeNull();
  expect(within(row).queryByText("history")).toBeNull();
});

test("an ended grant and a removal from the previous barn say what they were and when, and offer nothing", async () => {
  render(<HorseLedgerAccessPanel horseId="h1" />);
  const ended = await screen.findByTestId("ledger-grant-elsewhere-revoked");
  expect(ended).toHaveTextContent("Access given at a previous barn");
  expect(ended).toHaveTextContent("from 2026-10-01 · ended 2026-10-20");
  expect(within(ended).queryByRole("button")).toBeNull();
  const removal = screen.getByTestId("custodian-removal-elsewhere-approved");
  expect(removal).toHaveTextContent("A custodian removal at a previous barn");
  expect(removal).toHaveTextContent("requested 2026-10-05 · took effect 2026-10-06");
  expect(within(removal).queryByRole("button")).toBeNull();
  expect(screen.getByTestId("custodian-removed-elsewhere")).toHaveTextContent(
    "One person was removed from this horse's care at a previous barn (2026-10-06). They stay removed here.");
});
