// Owner transparency T3: care-note inputs say the owner can read them; the old staff-only warnings field says so too.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
let mockActor = { id: "staff", barn_id: "barn", role: "barn_manager" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ api: { post: jest.fn(), get: jest.fn() }, activeBarn: { get: () => "barn" }, fmtDateTime: (s) => s }));
jest.mock("../lib/writeQueue", () => ({ enqueue: jest.fn(), subscribe: () => () => {}, prepareDailyCheckKey: jest.fn() }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: () => ({
  disabled: false, locked: false, pending: null, busy: false, recovery: { status: "inactive" }, requestConfig: {},
  capture: () => () => true, guardLeave: (action) => action(), execute: jest.fn() }) }));
import { api } from "../lib/api";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { forgetStaffNotesAvailability } from "../components/OwnerReadsHint";
import { CareProfileSectionDrawer, DailyCheckDrawer } from "./CareLedgerTab";

const FEEDING = [
  { name: "grain_feed_type", kind: "text", label: "Grain / feed type" },
  { name: "amount_value", kind: "number", label: "Amount" },
  { name: "prep_instructions", kind: "textarea", label: "Prep instructions" },
  { name: "staff_only_warnings", kind: "textarea", label: "Handling warnings" },
];
const drawer = (initial) => render(<CareProfileSectionDrawer section="feeding" title="Feeding" eyebrow="Edit" horseId="h1"
  initial={initial} fields={FEEDING} onClose={jest.fn()} onSaved={jest.fn()} />);
const hintFor = (testid) => {  // the hint follows the label, outside the field's accessible name
  const next = screen.getByTestId(testid).closest("label").nextElementSibling;
  return next?.dataset?.testid === "owner-reads-hint" ? next : null;
};

beforeEach(() => {
  forgetStaffNotesAvailability(); api.get.mockReset();
  api.get.mockResolvedValue({ data: { items: [] } });
  useProtectedDraft.mockReturnValue({ status: "account", ready: true, update: jest.fn(), preserve: jest.fn(), complete: jest.fn(), guardLeave: jest.fn() });
});

test("care-profile text fields carry the hint; numbers do not", async () => {
  drawer({});
  expect(hintFor("horse-ledger-feeding-field-grain_feed_type")).not.toBeNull();
  expect(hintFor("horse-ledger-feeding-field-prep_instructions")).not.toBeNull();
  expect(hintFor("horse-ledger-feeding-field-amount_value")).toBeNull();
  await waitFor(() => expect(screen.getAllByTestId("owner-reads-staff-note-link").length).toBeGreaterThan(0));
});

test("handling warnings no longer claim to be staff-only, and ask for a move when they hold text", () => {
  const { unmount } = drawer({ staff_only_warnings: "Bolts his feed" });
  expect(screen.queryByText(/staff-only warnings/i)).toBeNull();
  expect(screen.getByText("Handling warnings")).toBeInTheDocument();
  expect(hintFor("horse-ledger-feeding-field-staff_only_warnings")).not.toBeNull();
  expect(screen.getByTestId("handling-warnings-move-banner")).toHaveTextContent("the owner can now read it");
  unmount();
  drawer({});
  fireEvent.change(screen.getByTestId("horse-ledger-feeding-field-staff_only_warnings"), { target: { value: "New note" } });
  expect(screen.queryByTestId("handling-warnings-move-banner")).toBeNull();  // only text written while it was staff-only
});

test("daily-check notes and observations carry the hint", () => {
  render(<DailyCheckDrawer horseId="h1" mode="new" initialType="general" onClose={jest.fn()} onSaved={jest.fn()} />);
  expect(hintFor("daily-check-drawer-notes")).not.toBeNull();
  expect(hintFor("daily-check-payload-general-observation")).not.toBeNull();
});
