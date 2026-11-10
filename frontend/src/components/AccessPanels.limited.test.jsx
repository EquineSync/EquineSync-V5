// FF-07-R001 (C27): a reader who does not act (a paying-account link, a
// guardian, a minor owner) sees what access exists on the horse, not who holds
// it, and is offered nothing to act on.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "kid-owner", role: "horse_owner" } }) }));
jest.mock("./PrivacyNudge", () => () => null);
jest.mock("./CareEditorStatus", () => () => null);
const mockEnabled = [];
jest.mock("../hooks/useCareEditor", () => (options) => {
  const { api } = require("../lib/api");
  mockEnabled.push(options.enabled);
  return { read: api.get, execute: jest.fn(), disabled: false, busy: false, pending: false, locked: false,
           requestConfig: {}, guardLeave: (action) => action() };
});

import { api } from "../lib/api";
import HorseLedgerAccessPanel from "./HorseLedgerAccessPanel";
import LeaseeGrantsPanel from "./LeaseeGrantsPanel";

test("the ledger access list shows the access, not who holds it, and offers no actions", async () => {
  api.get.mockResolvedValue({ data: {
    items: [{ id: "g1", category: "provider", category_label: "Provider", status: "active", in_effect: true,
              created_at: "2026-10-01", redacted_fields: ["owner_identity"], grantee_withheld: true }],
    viewer_role: "owner", owner_controls: false, people_shown: false, listing: { state: "not_listed" },
    no_hide_rule: "x", categories: [], redactions: [], active_viewer_user_ids: [], removed_custodian_user_ids: [],
    custodian_removals: [{ id: "r1", status: "approved", target_role: "trainer", created_at: "2026-07-01" },
                         // An open request: a limited reader is still offered no cancel.
                         { id: "r2", status: "pending_owner_approval", target_role: "trainer", created_at: "2026-11-01",
                           initiated_by_user_id: "kid-owner" }],
    custodian_candidates: null } });
  render(<HorseLedgerAccessPanel horseId="h1" />);
  const row = await screen.findByTestId("ledger-grant-g1");
  expect(row).toHaveTextContent("Not shown");
  expect(row).toHaveTextContent("some records redacted");
  expect(row).not.toHaveTextContent("granted by");
  expect(screen.queryByTestId("ledger-grant-preview-g1")).toBeNull();
  expect(screen.queryByTestId("ledger-grant-history-g1")).toBeNull();
  expect(screen.queryByTestId("ledger-grant-revoke-g1")).toBeNull();
  expect(screen.queryByTestId("ledger-grant-open")).toBeNull();
  expect(screen.queryByTestId("custodian-removal-open")).toBeNull();
  expect(screen.getByTestId("custodian-removal-r1")).toHaveTextContent("Remove a trainer");
  expect(screen.queryByTestId("custodian-removal-cancel-r2")).toBeNull();
  expect(mockEnabled[mockEnabled.length - 1]).toBe(false);                 // no draft to keep, so no recovery check to fail
});

test("the lease list shows each lease's state, not who holds it, and offers no actions", async () => {
  api.get.mockResolvedValue({ data: {
    items: [{ id: "l1", status: "active", created_at: "2026-10-01", grantee_withheld: true }],
    viewer_role: "owner", people_shown: false, active_lessee_user_ids: [], record_only_notice: "Record only.",
    permitted_use_options: [] } });
  render(<LeaseeGrantsPanel horseId="h1" />);
  const row = await screen.findByTestId("leasee-grant-l1");
  expect(row).toHaveTextContent("Not shown");
  expect(screen.queryByTestId("leasee-grant-history-l1")).toBeNull();
  expect(screen.queryByTestId("leasee-grant-revoke-l1")).toBeNull();
  expect(screen.queryByTestId("leasee-grant-terms-l1")).toBeNull();
  expect(screen.queryByTestId("leasee-grant-open")).toBeNull();
  expect(mockEnabled[mockEnabled.length - 1]).toBe(false);
});

test("the draft editor is on for someone who can issue, on both lists", async () => {
  api.get.mockResolvedValue({ data: {
    items: [], viewer_role: "owner", owner_controls: true, people_shown: true, listing: { state: "not_listed" }, no_hide_rule: "x",
    categories: [], redactions: [], active_viewer_user_ids: [], removed_custodian_user_ids: [], custodian_removals: [],
    custodian_candidates: null, active_lessee_user_ids: [], record_only_notice: "Record only.", permitted_use_options: [] } });
  for (const Panel of [HorseLedgerAccessPanel, LeaseeGrantsPanel]) {
    mockEnabled.length = 0;
    const { unmount } = render(<Panel horseId="h1" />);
    await waitFor(() => expect(mockEnabled[mockEnabled.length - 1]).toBe(true));
    unmount();
  }
});

test("someone with the owner's controls is told about this horse, since a guardian can be one", async () => {
  api.get.mockResolvedValue({ data: {
    items: [], viewer_role: "owner", owner_controls: true, people_shown: true, listing: { state: "not_listed" }, no_hide_rule: "x",
    categories: [], redactions: [], active_viewer_user_ids: [], removed_custodian_user_ids: [], custodian_removals: [],
    custodian_candidates: null } });
  render(<HorseLedgerAccessPanel horseId="h1" />);
  expect(await screen.findByText(/You see everything about this horse/)).toBeInTheDocument();
});
