// FF-05-R005 (R005-B): the manual fallback from guided migration. The guide links to the existing Bulk Import
// (/settings/import) for the people that route admits, so a person can load records as a CSV without the assistant:
// choose the record type, preview every row, correct and preview again, and create official records only by confirming
// the selected ready rows. Bulk Import keeps their CSV input privately for recovery before that, and the words say so.
// The link is plain navigation. It reads nothing and sends nothing, and the inbox's own authorization stays at the
// inbox's own Connect Gmail.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import "@testing-library/jest-dom";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import AiWorkflowPanel from "./AiWorkflowPanel";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true, preserve: jest.fn(), complete: jest.fn(), guardLeave: (fn) => fn() }) }));
jest.mock("../context/InputRecoveryContext", () => ({ RecoveryStatus: () => null }));
let mockUser = null;
jest.mock("../context/AuthContext", () => ({ useAuth: () => (mockUser ? { user: mockUser } : null) }));

const WORDS = "Prefer to bring in records yourself, without the assistant? Bulk Import loads a CSV of horses, owners, riders and other records: choose the record type, preview every row, and correct the CSV and preview again as needed. Your CSV text and file are kept privately so the work can be recovered. Official records are created only when you confirm the selected ready rows.";
const OFF = { available: false, reason: "Gmail import is not switched on in this environment.", can_connect: true, connection: null };
const ON = { available: true, reason: null, can_connect: true, connection: null, clients: { web: true, ios: false } };
const serve = (caps) => api.get.mockImplementation(async (path) => ({ data: path === "/inbox/gmail/capabilities" ? caps : { workflows: [] } }));

function Where() { const l = useLocation(); return <p data-testid="where">{l.pathname}{l.search}</p>; }
const setup = (panel) => render(
  <MemoryRouter initialEntries={["/setup/facility"]}>
    <Routes>
      <Route path="/setup/facility" element={<>{panel}<Where /></>} />
      <Route path="/settings/import" element={<><p>Bulk Import page</p><Where /></>} />
    </Routes>
  </MemoryRouter>);

beforeEach(() => { jest.clearAllMocks(); window.sessionStorage.clear(); mockUser = null; serve(OFF); api.post.mockResolvedValue({ data: {} }); });

test.each(["admin", "barn_owner", "barn_manager"])("the guide offers %s the manual CSV import, and the link goes to Bulk Import with nothing sent", async (role) => {
  mockUser = { id: "u1", role, barn_id: "barn-a" };
  setup(<AiWorkflowPanel guidedMigration />);
  const line = await screen.findByTestId("migration-manual-import");
  expect(line).toHaveTextContent(WORDS);
  const link = within(line).getByRole("link", { name: "Open Bulk Import" });
  expect(link).toHaveAttribute("href", "/settings/import");                   // the existing route, no record type chosen for them
  fireEvent.click(link);
  expect(await screen.findByText("Bulk Import page")).toBeInTheDocument();
  expect(screen.getByTestId("where").textContent).toBe("/settings/import");
  expect(api.post).not.toHaveBeenCalled();
  expect(api.get.mock.calls.map(([path]) => path)).toEqual(["/inbox/gmail/capabilities"]);   // the guide's one read, as before
});

test.each([
  ["a trainer", { role: "trainer" }], ["a groom", { role: "groom" }], ["a working student", { role: "working_student" }],
  ["a horse owner", { role: "horse_owner" }], ["a guardian", { role: "parent" }], ["a rider", { role: "rider" }],
  ["a service provider", { role: "service_provider" }], ["a vet", { role: "veterinarian" }], ["a farrier", { role: "farrier" }],
  ["someone not signed in", null],
])("Bulk Import's route doesn't admit %s, so the guide offers them no link to it", async (_who, user) => {
  mockUser = user ? { id: "u1", barn_id: "barn-a", ...user } : null;
  setup(<AiWorkflowPanel guidedMigration />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/inbox/gmail/capabilities"));
  expect(screen.getByRole("heading", { name: "Migrate your existing records with AI" })).toBeInTheDocument();
  expect(screen.queryByTestId("migration-manual-import")).not.toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "Open Bulk Import" })).not.toBeInTheDocument();
  expect(screen.queryByText(/Bulk Import loads a CSV/)).not.toBeInTheDocument();
});

test("the plain workflows panel on the AI Assistant page carries no link to Bulk Import", async () => {
  mockUser = { id: "u1", role: "barn_owner", barn_id: "barn-a" };
  setup(<AiWorkflowPanel />);
  expect(screen.getByRole("heading", { name: "Review several sources together" })).toBeInTheDocument();
  expect(screen.queryByTestId("migration-manual-import")).not.toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "Open Bulk Import" })).not.toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalled();
});

test("with the inbox available and no mailbox linked, the manual link and Connect Gmail stay apart: the link asks for no Gmail permission", async () => {
  mockUser = { id: "u1", role: "barn_manager", barn_id: "barn-a" };
  serve(ON);
  setup(<AiWorkflowPanel guidedMigration />);
  const inbox = await screen.findByTestId("migration-inbox");
  const line = screen.getByTestId("migration-manual-import");
  expect(within(inbox).getByRole("button", { name: "Connect Gmail" })).toBeInTheDocument();   // authorization only at the inbox's own step
  expect(within(inbox).queryByRole("link", { name: "Open Bulk Import" })).not.toBeInTheDocument();
  expect(within(line).queryByRole("button", { name: /Connect Gmail/ })).not.toBeInTheDocument();
  expect(line).not.toHaveTextContent(/Gmail|inbox/i);
  fireEvent.click(within(line).getByRole("link", { name: "Open Bulk Import" }));
  expect(await screen.findByText("Bulk Import page")).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();                                     // no /inbox/gmail/connect/start
  expect(window.sessionStorage.getItem("equinesync.inbox_gmail.return")).toBeNull();
});

test("the supplied-file guidance stays as it was: the manual link adds to it and replaces nothing", async () => {
  mockUser = { id: "u1", role: "admin", barn_id: "barn-a" };
  setup(<AiWorkflowPanel guidedMigration />);
  await screen.findByTestId("migration-manual-import");
  expect(screen.getByText(/^Upload PNG, JPEG, WebP, PDF or CSV/)).toHaveTextContent(
    "Upload PNG, JPEG, WebP, PDF or CSV, or paste text. Export spreadsheets as CSV; native Excel, Numbers and OpenDocument files are not supported here.");
  expect(screen.getByText(/^Start with the records you have/)).toBeInTheDocument();
  expect(screen.getByText(/^Inbox search is unavailable here/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Open private workflows" })).toBeInTheDocument();
});
