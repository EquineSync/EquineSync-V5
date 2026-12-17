// FF-05-R005 (R005-A): only two of the server's answers say something about the connection itself
// (lib/inboxGmail.js connectionProblem): 409 inbox_reconnect_required and 404 inbox_not_connected. Every other
// failure, coded or not, leaves the guide's offer as it is: Gmail still reads as connected and the search stays.
// (The mutant run at 55f06957 left "any coded error reads as a connection problem" uncaught: the tests then only
// seeded failures whose detail was plain text.)
import React from "react";
import { fireEvent, render, screen, within } from "@testing-library/react";
import "@testing-library/jest-dom";
import AiWorkflowPanel from "./AiWorkflowPanel";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true, preserve: jest.fn(async () => true), complete: jest.fn(async () => true), guardLeave: (fn) => fn() }) }));
jest.mock("../context/InputRecoveryContext", () => ({ RecoveryStatus: () => null }));

const CONNECTED = { available: true, reason: null, can_connect: true, clients: { web: true, ios: false },
  connection: { id: "inbox_1", account_email: "office@gmail.example", status: "active" } };
const MESSAGE = { message_id: "m1", sender: "office@hayco.example", subject: "Feed board photo", date: "2026-10-20T10:00:00Z",
  parts: [{ part_id: "1", kind: "attachment", filename: "feed-board.jpg", mime_type: "image/jpeg", size: 2048, importable: true, imported_source_id: null }] };
const WORKFLOW = { id: "w1", title: "Supplied migration", revision: 1, units: [], capabilities: {}, sources: [{ id: "source1", client_id: "client1",
  label: "Feed board", source_type: "care_evidence", version: "v1", state: "empty", attempt_count: 0, capabilities: { can_generate: true, can_cancel: true } }] };
// The server's own coded answers that are not about the connection (core/inbox_gmail.py).
const coded = (status, code, message) => ({ response: { status, data: { detail: { code, message } } } });
const DOWN = coded(502, "inbox_provider_unavailable", "Gmail did not answer. Nothing was changed; try again.");
const UNSET = coded(503, "inbox_not_configured", "Gmail import is not configured.");

beforeEach(() => {
  jest.clearAllMocks(); window.sessionStorage.clear();
  api.get.mockImplementation(async (path) => ({ data: path === "/inbox/gmail/capabilities" ? CONNECTED
    : path === "/ai/workflows" ? { workflows: [WORKFLOW] } : { workflow: WORKFLOW } }));
});

test.each([
  ["a search Gmail didn't answer", "search", DOWN],
  ["an import Gmail didn't answer", "import", DOWN],
  ["a search refused because Gmail import isn't set up", "search", UNSET],
])("%s says so and changes nothing about the connection: Gmail still reads as connected and the search stays", async (_what, step, failure) => {
  api.post.mockImplementation(async (path) => {
    if (path === "/inbox/gmail/search" && step === "import") return { data: { messages: [MESSAGE] } };
    throw failure;
  });
  render(<AiWorkflowPanel guidedMigration />);
  const note = await screen.findByTestId("migration-inbox");
  fireEvent.click(screen.getByText("Open private workflows"));
  fireEvent.click(await screen.findByRole("button", { name: /Open Supplied migration/ }));
  await screen.findByRole("heading", { name: "Supplied migration" });
  fireEvent.click(screen.getByRole("button", { name: "Search Gmail for Feed board" }));
  const picker = within(screen.getByRole("group", { name: "Search Gmail for Feed board" }));
  fireEvent.click(picker.getByRole("button", { name: "Search Gmail" }));
  if (step === "import") fireEvent.click(await picker.findByRole("button", { name: "Use feed-board.jpg (Feed board photo) for Feed board" }));
  expect(await picker.findByRole("alert")).toHaveTextContent(failure.response.data.detail.message);
  expect(note).toHaveTextContent("Gmail is connected (read-only) as office@gmail.example");
  expect(within(note).queryByRole("button", { name: /Connect Gmail/ })).not.toBeInTheDocument();
  expect(screen.getByRole("group", { name: "Search Gmail for Feed board" })).toBeInTheDocument();
  expect(picker.getByRole("button", { name: "Search Gmail" })).toBeEnabled();   // it can be tried again
  expect(screen.queryByText(/: confirmed\./)).not.toBeInTheDocument();
  expect(api.get.mock.calls.filter(([path]) => path === "/inbox/gmail/capabilities")).toHaveLength(1);
});
