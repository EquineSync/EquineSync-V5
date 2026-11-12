// The lead, 11 Nov 2026: the access list carries no account ids. The server says whether this reader gave a grant
// (granted_by_me), which is what a trainer's End follows, and a grantee with no name and no email reads "Not named".
import React from "react";
import { render, screen } from "@testing-library/react";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => (s ? s.slice(0, 10) : s) }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "trainer-1", role: "trainer" } }) }));
jest.mock("./PrivacyNudge", () => () => null);
jest.mock("./CareEditorStatus", () => () => null);
jest.mock("../hooks/useCareEditor", () => () => {
  const { api } = require("../lib/api");
  return { read: api.get, execute: jest.fn(), disabled: false, busy: false, pending: false, locked: false,
           requestConfig: {}, guardLeave: (action) => action() };
});

import { api } from "../lib/api";
import HorseLedgerAccessPanel from "./HorseLedgerAccessPanel";

const grant = (over) => ({ status: "active", category: "provider", category_label: "Vet, farrier, or other provider",
  created_at: "2026-11-01T00:00:00Z", ends_at: null, redactions: [], in_effect: true, can_extend: false, history: [],
  ...over });
const asTrainer = (items) => ({ data: { items, viewer_role: "trainer", owner_controls: false, listing: { state: "not_listed" },
  no_hide_rule: "x", categories: [], redactions: [], custodian_removals: [] } });

beforeEach(() => { jest.clearAllMocks(); });

test("a trainer is offered End on the grants they gave, and only those", async () => {
  api.get.mockResolvedValue(asTrainer([
    grant({ id: "mine", granted_by_me: true, grantee: { full_name: "Fay", role: "farrier" } }),
    grant({ id: "owners", granted_by_me: false, grantee: { full_name: "Vic", role: "veterinarian" } }),
  ]));
  render(<HorseLedgerAccessPanel horseId="h1" />);
  expect(await screen.findByTestId("ledger-grant-revoke-mine")).toBeInTheDocument();
  expect(screen.queryByTestId("ledger-grant-revoke-owners")).toBeNull();
});

test("a grantee with no name and no email reads Not named, never an id", async () => {
  api.get.mockResolvedValue(asTrainer([grant({ id: "g1", granted_by_me: false, grantee: null, grantee_email: null })]));
  render(<HorseLedgerAccessPanel horseId="h1" />);
  expect(await screen.findByTestId("ledger-grant-g1")).toHaveTextContent("Not named");
});

test("an account with no name reads by its role, still never by id", async () => {
  api.get.mockResolvedValue(asTrainer([grant({ id: "g2", granted_by_me: false, grantee: { full_name: null, role: "farrier" }, grantee_email: null })]));
  render(<HorseLedgerAccessPanel horseId="h1" />);
  expect(await screen.findByTestId("ledger-grant-g2")).toHaveTextContent("Not named (farrier)");
});
