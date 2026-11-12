// Providers 5a (lead, 11 Nov 2026): the owner side extends a provider's access in place. The server says which grants
// may be extended (can_extend); the panel offers it there only, sends the new end through the editor command, and the
// grant's history says from when to when.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => (s ? s.slice(0, 10) : s) }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "owner-1", role: "horse_owner" } }) }));
jest.mock("./PrivacyNudge", () => () => null);
jest.mock("./CareEditorStatus", () => () => null);
const mockExecute = jest.fn();
jest.mock("../hooks/useCareEditor", () => () => {
  const { api } = require("../lib/api");
  return { read: api.get, execute: mockExecute, disabled: false, busy: false, pending: false, locked: false,
           requestConfig: {}, guardLeave: (action) => action() };
});

import { api } from "../lib/api";
import { toast } from "sonner";
import HorseLedgerAccessPanel from "./HorseLedgerAccessPanel";

const grant = (over = {}) => ({
  id: "g1", status: "active", category: "provider", category_label: "Vet, farrier, or other provider",
  grantee: { full_name: "Vic", role: "veterinarian" }, created_at: "2026-11-01T00:00:00Z", ends_at: "2026-12-01T23:59:59Z",
  redactions: [], in_effect: true, can_extend: true,
  history: [{ event: "granted", at: "2026-11-01T00:00:00Z" },
            { event: "extended", at: "2026-11-10T00:00:00Z", previous_ends_at: "2026-11-20T23:59:59Z", ends_at: "2026-12-01T23:59:59Z" }],
  ...over });
const panel = (items) => ({ data: { items, viewer_role: "owner", owner_controls: true, listing: { state: "not_listed" },
  no_hide_rule: "x", categories: [], redactions: [], custodian_removals: [] } });

beforeEach(() => {
  mockExecute.mockReset().mockResolvedValue({ data: { ok: true } });
  toast.success.mockReset();
});

const terms = { grant_id: "g1", category_label: "Vet, farrier, or other provider", purpose: "Lameness workup",
  previous_ends_at: "2026-12-01T23:59:59Z", ends_at: "2027-01-15T23:59:59Z", redacted_fields: [],
  limitations: ["Nothing material can be hidden.", "Records added later are included.", "Ending stops access from then on."] };

test("an extendable provider grant offers extend: review what it means, then confirm through the editor", async () => {
  api.get.mockImplementation((url) => Promise.resolve(url.endsWith("/extension") ? { data: terms } : panel([grant()])));
  render(<HorseLedgerAccessPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("ledger-grant-extend-g1"));
  const to = screen.getByTestId("ledger-extend-to");
  expect(to).toHaveAttribute("min", "2026-12-02");   // later than the current end only
  expect(screen.getByText(/New end date \(now 2026-12-01\)/)).toBeInTheDocument();
  await userEvent.type(to, "2027-01-15");
  expect(screen.queryByTestId("ledger-extend-confirm")).toBeNull();   // nothing to confirm until it's reviewed
  await userEvent.click(screen.getByTestId("ledger-extend-review"));
  const shown = await screen.findByTestId("ledger-extend-review-g1");
  expect(screen.getByTestId("ledger-extend-review-dates")).toHaveTextContent("Ends 2027-01-15 instead of 2026-12-01");
  expect(screen.getByTestId("ledger-extend-review-limitations")).toHaveTextContent("Records added later are included.");
  expect(shown).toHaveTextContent("for: Lameness workup");
  await userEvent.click(screen.getByTestId("ledger-extend-confirm"));
  await waitFor(() => expect(mockExecute).toHaveBeenCalled());
  expect(mockExecute.mock.calls[0]).toEqual(["extend", { grant_id: "g1", ends_at: "2027-01-15T23:59:59Z", confirmed: true }]);
});

test("extend is offered only where the server says so", async () => {
  api.get.mockResolvedValue(panel([grant({ can_extend: false })]));
  render(<HorseLedgerAccessPanel horseId="h1" />);
  await screen.findByTestId("ledger-grant-g1");
  expect(screen.queryByTestId("ledger-grant-extend-g1")).toBeNull();
});

test("no new date, nothing to review or send", async () => {
  api.get.mockResolvedValue(panel([grant()]));
  render(<HorseLedgerAccessPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("ledger-grant-extend-g1"));
  await userEvent.click(screen.getByTestId("ledger-extend-review"));
  // the panel's own reads only (with 5b, its providers' open requests too): never the extension's review
  expect(api.get.mock.calls.filter(([url]) => url.endsWith("/extension"))).toEqual([]);
  expect(mockExecute).not.toHaveBeenCalled();
});

test("the history says from when to when it was extended", async () => {
  api.get.mockResolvedValue(panel([grant()]));
  render(<HorseLedgerAccessPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("ledger-grant-history-g1"));
  expect(await screen.findByText(/extended · from 2026-11-20 to 2026-12-01/)).toBeInTheDocument();
});
