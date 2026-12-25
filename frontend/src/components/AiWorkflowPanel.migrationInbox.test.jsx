// FF-05-R005 (R005-A): the inbox step inside guided migration. The server says whether Gmail import is available
// (HLC_FEATURES=inbox_gmail) and whether this person has connected; the guide never assumes either. With the switch
// off it says what it always said. Connected, a person searches their own inbox on a source and chooses one email
// part, which is imported read-only the existing way and becomes that source's file. The assistant never searches.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import "@testing-library/jest-dom";
import AiWorkflowPanel from "./AiWorkflowPanel";
import { api } from "../lib/api";
import { takeGmailFinisher } from "../lib/inboxGmail";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
const mockPreserve = jest.fn(); const mockComplete = jest.fn(); let mockRecovery;
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: (options) => { mockRecovery = options; return { ready: true, preserve: mockPreserve, complete: mockComplete, guardLeave: (fn) => fn() }; } }));
jest.mock("../context/InputRecoveryContext", () => ({ RecoveryStatus: () => <p>Private recovery available</p> }));

const UNAVAILABLE = "Inbox search is unavailable here. No email account is connected through this guide. Inbox access requires a separately authorized connection; you can supply selected email text or screenshots yourself.";
const OFF = { available: false, reason: "Gmail import is not switched on in this environment.", can_connect: true, connection: null };
const ON = { available: true, reason: null, can_connect: true, connection: null, clients: { web: true, ios: false } };
const CONNECTED = { ...ON, connection: { id: "inbox_1", account_email: "office@gmail.example", status: "active" } };
const MESSAGE = { message_id: "m1", sender: "office@hayco.example", subject: "Feed board photo", date: "2026-10-20T10:00:00Z",
  parts: [
    { part_id: "1", kind: "attachment", filename: "feed-board.jpg", mime_type: "image/jpeg", size: 2048, importable: true, imported_source_id: null },
    { part_id: "2", kind: "attachment", filename: "archive.zip", mime_type: "application/zip", size: 99, importable: false, reason: "This file type can't be imported." },
  ] };
const source = (extra = {}) => ({ id: "source1", client_id: "client1", label: "Feed board", source_type: "care_evidence", version: "v1", state: "empty",
  attempt_count: 0, capabilities: { can_generate: true, can_cancel: true }, ...extra });
const workflow = (extra = {}) => ({ id: "w1", title: "Supplied migration", revision: 1, sources: [source()], units: [], capabilities: {}, ...extra });
let current;
const serve = (caps) => { api.get.mockImplementation(async (path) => {
  if (path === "/inbox/gmail/capabilities") { if (caps instanceof Error) throw caps; return { data: caps }; }
  return { data: path === "/ai/workflows" ? { workflows: [current] } : { workflow: current } };
}); };
const posts = (path) => api.post.mock.calls.filter((call) => call[0] === path);
async function openWorkflow() {
  fireEvent.click(screen.getByText("Open private workflows"));
  fireEvent.click(await screen.findByRole("button", { name: /Open Supplied migration/ }));
  await screen.findByRole("heading", { name: "Supplied migration" });
}

beforeEach(() => {
  jest.clearAllMocks(); window.sessionStorage.clear(); current = workflow();
  mockPreserve.mockResolvedValue(true); mockComplete.mockResolvedValue(true);
  api.post.mockImplementation(async (path, body) => {
    if (path === "/inbox/gmail/search") return { data: { messages: [MESSAGE] } };
    if (path === "/inbox/gmail/import") return { data: { source: { id: "ai_src_1", source_type: body.source_type, status: "uploaded", mime_type: "image/jpeg" }, already_imported: false } };
    return { data: { workflow: { ...current, revision: 2 }, command: { request_id: body.request_id, action: body.action || "create", state: "completed" } } };
  });
});

test("with the switch off the guide says what it said before, offers no connection and no inbox search", async () => {
  serve(OFF);
  render(<AiWorkflowPanel guidedMigration />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/inbox/gmail/capabilities"));
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(screen.getByText(/Inbox search is unavailable here/)).toHaveTextContent(UNAVAILABLE);
  expect(screen.queryByRole("button", { name: "Connect Gmail" })).not.toBeInTheDocument();
  expect(screen.queryByTestId("migration-inbox")).not.toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(1); expect(api.post).not.toHaveBeenCalled();   // the one read, and nothing else
  await openWorkflow();
  expect(screen.queryByRole("button", { name: /Search Gmail/ })).not.toBeInTheDocument();
  expect(screen.getByText(/Inbox searches require a separately authorized connection and are unavailable here/)).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test.each([
  ["the capabilities read fails", new Error("offline")],
  ["the answer isn't one the guide understands", { anything: "else" }],
  ["the person's role may not connect an inbox", { ...ON, can_connect: false }],
])("when %s, the guide says inbox search is unavailable and offers nothing", async (_why, caps) => {
  serve(caps);
  render(<AiWorkflowPanel guidedMigration />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/inbox/gmail/capabilities"));
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(screen.getByText(/Inbox search is unavailable here/)).toHaveTextContent(UNAVAILABLE);
  expect(screen.queryByRole("button", { name: "Connect Gmail" })).not.toBeInTheDocument();
  await openWorkflow();
  expect(screen.queryByRole("button", { name: /Search Gmail/ })).not.toBeInTheDocument();
});

test("the plain workflows panel never asks about an inbox", async () => {
  serve(CONNECTED);
  render(<AiWorkflowPanel />);
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(api.get).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("Open private workflows"));
  await screen.findByRole("button", { name: /Open Supplied migration/ });
  expect(api.get.mock.calls.map((call) => call[0])).not.toContain("/inbox/gmail/capabilities");
});

test("with no mailbox linked the guide says inbox search needs the person's permission, and Connect Gmail goes only to Google and comes back here", async () => {
  serve(ON);
  const assign = jest.fn(); const original = window.location;
  delete window.location; window.location = { ...original, assign };
  try {
    api.post.mockResolvedValueOnce({ data: { authorization_url: "https://accounts.google.com/o/oauth2/v2/auth?x=1" } });
    render(<AiWorkflowPanel guidedMigration />);
    const note = await screen.findByTestId("migration-inbox");
    expect(note).toHaveTextContent("Inbox search needs your own permission");
    expect(note).toHaveTextContent("nothing in your mailbox is read until you do");
    expect(screen.queryByText(/Inbox search is unavailable here/)).not.toBeInTheDocument();
    expect(api.post).not.toHaveBeenCalled();                                   // nothing until the person asks
    fireEvent.click(within(note).getByRole("button", { name: "Connect Gmail" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://accounts.google.com/o/oauth2/v2/auth?x=1"));
    expect(api.post).toHaveBeenCalledWith("/inbox/gmail/connect/start", { client: "web" });
    expect(window.sessionStorage.getItem("equinesync.inbox_gmail.return")).toBe("migration");
    // The page is leaving for Google, so the button is off; Back from Google can show this page as it was left.
    expect(within(note).getByRole("button", { name: "Connect Gmail" })).toBeDisabled();
    fireEvent(window, Object.assign(new Event("pageshow"), { persisted: false }));
    expect(within(note).getByRole("button", { name: "Connect Gmail" })).toBeDisabled();
    fireEvent(window, Object.assign(new Event("pageshow"), { persisted: true }));
    expect(within(note).getByRole("button", { name: "Connect Gmail" })).toBeEnabled();
    await openWorkflow();
    expect(screen.queryByRole("button", { name: /Search Gmail/ })).not.toBeInTheDocument();   // not connected: nothing to search
    expect(screen.getByText(/Only this supplied source is available to the assistant/)).toHaveTextContent("Inbox search needs your own Gmail connection, and none is active.");
  } finally { window.location = original; }
});

test("a sign-in address that isn't Google's is refused, and nothing is remembered", async () => {
  serve(ON);
  const assign = jest.fn(); const original = window.location;
  delete window.location; window.location = { ...original, assign };
  try {
    api.post.mockResolvedValueOnce({ data: { authorization_url: "https://evil.example/oauth" } });
    render(<AiWorkflowPanel guidedMigration />);
    fireEvent.click(within(await screen.findByTestId("migration-inbox")).getByRole("button", { name: "Connect Gmail" }));
    expect(await screen.findByText("Gmail sign-in could not be started.")).toBeInTheDocument();
    expect(assign).not.toHaveBeenCalled();
    expect(window.sessionStorage.getItem("equinesync.inbox_gmail.return")).toBeNull();
  } finally { window.location = original; }
});

test("connected, a person searches their inbox on a source, chooses one file, and it becomes that source's file for extraction", async () => {
  serve(CONNECTED);
  render(<AiWorkflowPanel guidedMigration />);
  const note = await screen.findByTestId("migration-inbox");
  expect(note).toHaveTextContent("Gmail is connected (read-only) as office@gmail.example");
  expect(note).toHaveTextContent("The assistant never searches your inbox itself");
  expect(within(note).queryByRole("button", { name: "Connect Gmail" })).not.toBeInTheDocument();
  await openWorkflow();
  expect(screen.queryByText(/are unavailable here/)).not.toBeInTheDocument();
  expect(screen.getByText(/Only this supplied source is available to the assistant/)).toHaveTextContent("It never searches your inbox itself; an email reaches it only when you choose its file or text for a source.");
  expect(api.post).not.toHaveBeenCalled();                                     // connected is not searched
  fireEvent.click(screen.getByRole("button", { name: "Search Gmail for Feed board" }));
  const picker = within(screen.getByRole("group", { name: "Search Gmail for Feed board" }));
  fireEvent.change(picker.getByLabelText("Senders for Feed board"), { target: { value: "office@hayco.example, @feed.example" } });
  fireEvent.change(picker.getByLabelText("Subject words for Feed board"), { target: { value: "feed board" } });
  fireEvent.click(picker.getByRole("button", { name: "Search Gmail" }));
  await picker.findByText(/Feed board photo/);
  expect(api.post).toHaveBeenCalledWith("/inbox/gmail/search", { senders: ["office@hayco.example", "@feed.example"],
    after: null, before: null, has_attachment: true, subject_contains: "feed board" });
  expect(picker.getByText(/This file type can't be imported\./)).toBeInTheDocument();
  expect(picker.queryByRole("button", { name: /archive\.zip/ })).not.toBeInTheDocument();
  expect(posts("/inbox/gmail/import")).toHaveLength(0);                        // found is not imported
  fireEvent.click(picker.getByRole("button", { name: "Use feed-board.jpg (Feed board photo) for Feed board" }));
  expect(await screen.findByText(/feed-board\.jpg: confirmed\./)).toHaveTextContent("Chosen from your Gmail");
  expect(screen.getByText(/is now the file for Feed board/)).toHaveTextContent("feed-board.jpg from your Gmail is now the file for Feed board. Nothing has been sent for extraction.");
  expect(screen.queryByRole("group", { name: "Search Gmail for Feed board" })).not.toBeInTheDocument();   // the search closes
  expect(posts("/inbox/gmail/import")).toEqual([["/inbox/gmail/import",
    { request_id: "imp-m1-1", message_id: "m1", part_id: "1", source_type: "care_evidence" }]]);
  expect(posts("/ai/workflows/w1/commands")).toHaveLength(0);                  // chosen is not extracted
  fireEvent.click(screen.getByRole("button", { name: "Request extraction" }));
  await waitFor(() => expect(posts("/ai/workflows/w1/commands")).toHaveLength(1));
  expect(posts("/ai/workflows/w1/commands")[0][1]).toMatchObject({ action: "generate",
    payload: { source_slot_id: "source1", expected_source_version: "v1", source_id: "ai_src_1" } });
  expect(posts("/ai/workflows/w1/commands")[0][1].payload).not.toHaveProperty("source_text");
  expect(api.post.mock.calls.map((call) => call[0]).filter((path) => path.startsWith("/ai/draft-jobs"))).toEqual([]);   // no upload
});

test("a file already imported as another kind of source isn't attached, and the guide says why", async () => {
  serve(CONNECTED);
  api.post.mockImplementation(async (path, body) => {
    if (path === "/inbox/gmail/search") return { data: { messages: [MESSAGE] } };
    if (path === "/inbox/gmail/import") return { data: { source: { id: "ai_src_9", source_type: "invoice", status: "uploaded" }, already_imported: true } };
    return { data: { workflow: current, command: { request_id: body.request_id, action: body.action, state: "completed" } } };
  });
  render(<AiWorkflowPanel guidedMigration />);
  await screen.findByTestId("migration-inbox");
  await openWorkflow();
  fireEvent.click(screen.getByRole("button", { name: "Search Gmail for Feed board" }));
  const picker = within(screen.getByRole("group", { name: "Search Gmail for Feed board" }));
  fireEvent.click(picker.getByRole("button", { name: "Search Gmail" }));
  fireEvent.click(await picker.findByRole("button", { name: "Use feed-board.jpg (Feed board photo) for Feed board" }));
  expect(await picker.findByRole("alert")).toHaveTextContent("already imported as Supplier invoice or receipt");
  expect(screen.queryByText(/feed-board\.jpg: confirmed/)).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Request extraction" }));
  expect(await screen.findByText("Add source text or select a file before requesting extraction.")).toBeInTheDocument();
  expect(posts("/ai/workflows/w1/commands")).toHaveLength(0);
});

test("a source whose kind Gmail import doesn't take offers no inbox search", async () => {
  serve(CONNECTED);
  current = workflow({ sources: [source({ source_type: "barn_walk", label: "Walk notes" }), source({ id: "source2", client_id: "client2", label: "Ride file", source_type: "ride_data" })] });
  render(<AiWorkflowPanel guidedMigration barnWalk />);
  await screen.findByTestId("migration-inbox");
  await openWorkflow();
  expect(screen.queryByRole("button", { name: /Search Gmail/ })).not.toBeInTheDocument();
});

test("a person can submit a one-time Gmail search after clearing every filter", async () => {
  serve(CONNECTED);
  api.post.mockImplementation(async path => {
    if (path === "/inbox/gmail/search") return { data: { messages: [MESSAGE] } };
    throw new Error(path);
  });
  render(<AiWorkflowPanel guidedMigration />);
  await screen.findByTestId("migration-inbox");
  await openWorkflow();
  fireEvent.click(screen.getByRole("button", { name: "Search Gmail for Feed board" }));
  const picker = within(screen.getByRole("group", { name: "Search Gmail for Feed board" }));
  fireEvent.click(picker.getByLabelText("Only messages with attachments, for Feed board"));
  expect(posts("/inbox/gmail/search")).toHaveLength(0);
  fireEvent.click(picker.getByRole("button", { name: "Search Gmail" }));
  expect(await picker.findByRole("status")).toHaveTextContent("1 message found");
  expect(posts("/inbox/gmail/search")[0][1]).toEqual({ senders: [], after: null, before: null, has_attachment: false, subject_contains: null });
  expect(posts("/inbox/gmail/import")).toHaveLength(0);
});

test("a failed search says so and attaches nothing", async () => {
  serve(CONNECTED);
  api.post.mockImplementation(async (path) => {
    if (path === "/inbox/gmail/search") throw { response: { data: { detail: "Reconnect Gmail to search it." } } };
    throw new Error(path);
  });
  render(<AiWorkflowPanel guidedMigration />);
  await screen.findByTestId("migration-inbox");
  await openWorkflow();
  fireEvent.click(screen.getByRole("button", { name: "Search Gmail for Feed board" }));
  const picker = within(screen.getByRole("group", { name: "Search Gmail for Feed board" }));
  fireEvent.click(picker.getByRole("button", { name: "Search Gmail" }));
  expect(await picker.findByRole("alert")).toHaveTextContent("Reconnect Gmail to search it.");
  expect(screen.queryByText(/: confirmed\./)).not.toBeInTheDocument();
});

test("a Gmail connection that needs reconnecting is said so, offers the sign-in again and no inbox search", async () => {
  serve({ ...ON, connection: { id: "inbox_1", account_email: "office@gmail.example", status: "needs_reconnect" } });
  const assign = jest.fn(); const original = window.location;
  delete window.location; window.location = { ...original, assign };
  try {
    api.post.mockResolvedValueOnce({ data: { authorization_url: "https://accounts.google.com/o/oauth2/v2/auth?x=2" } });
    render(<AiWorkflowPanel guidedMigration />);
    const note = await screen.findByTestId("migration-inbox");
    expect(note).toHaveTextContent("Gmail (office@gmail.example) needs reconnecting before it can be searched");
    expect(note).not.toHaveTextContent("Gmail is connected");
    expect(within(note).queryByRole("button", { name: "Connect Gmail" })).not.toBeInTheDocument();
    fireEvent.click(within(note).getByRole("button", { name: "Connect Gmail Again" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://accounts.google.com/o/oauth2/v2/auth?x=2"));
    expect(window.sessionStorage.getItem("equinesync.inbox_gmail.return")).toBe("migration");
    await openWorkflow();
    expect(screen.queryByRole("button", { name: /Search Gmail/ })).not.toBeInTheDocument();
  } finally { window.location = original; }
});

async function openPicker() {
  render(<AiWorkflowPanel guidedMigration />);
  await screen.findByTestId("migration-inbox");
  await openWorkflow();
  fireEvent.click(screen.getByRole("button", { name: "Search Gmail for Feed board" }));
  const picker = within(screen.getByRole("group", { name: "Search Gmail for Feed board" }));
  fireEvent.click(picker.getByRole("button", { name: "Search Gmail" }));
  await picker.findByRole("status");                                           // the search has landed
  return picker;
}
const USE = "Use feed-board.jpg (Feed board photo) for Feed board";

test("a failed import says so and attaches nothing", async () => {
  serve(CONNECTED);
  api.post.mockImplementation(async (path) => {
    if (path === "/inbox/gmail/search") return { data: { messages: [MESSAGE] } };
    throw { response: { data: { detail: "Private AI storage is not configured" } } };
  });
  const picker = await openPicker();
  fireEvent.click(await picker.findByRole("button", { name: USE }));
  expect(await picker.findByRole("alert")).toHaveTextContent("Private AI storage is not configured");
  expect(screen.queryByText(/: confirmed\./)).not.toBeInTheDocument();
});

const deferImport = () => {
  const held = {};
  api.post.mockImplementation(async (path, body) => {
    if (path === "/inbox/gmail/search") return { data: { messages: [MESSAGE] } };
    if (path === "/inbox/gmail/import") return new Promise((resolve) => { held.land = () => resolve({ data: { source: { id: "ai_src_1", source_type: body.source_type, status: "uploaded" }, already_imported: false } }); });
    return { data: { workflow: { ...current, revision: 2 }, command: { request_id: body.request_id, action: body.action, state: "completed" } } };
  });
  return held;
};

test("while a chosen part is importing, the source's controls are off: nothing can be typed over it or sent for extraction", async () => {
  serve(CONNECTED);
  const held = deferImport();
  const picker = await openPicker();
  fireEvent.change(screen.getByLabelText("Source text for Feed board"), { target: { value: "Valencia, grain, 1" } });
  fireEvent.click(await picker.findByRole("button", { name: USE }));
  await waitFor(() => expect(posts("/inbox/gmail/import")).toHaveLength(1));
  expect(screen.getByLabelText("Source text for Feed board")).toBeDisabled();
  expect(screen.getByLabelText("File for Feed board")).toBeDisabled();
  expect(screen.getByRole("button", { name: "Request extraction" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Request extraction" }));
  expect(posts("/ai/workflows/w1/commands")).toHaveLength(0);                  // the older text is not sent
  await act(async () => { held.land(); });
  expect(await screen.findByText(/feed-board\.jpg: confirmed\./)).toBeInTheDocument();
  expect(screen.getByLabelText("Source text for Feed board")).toBeEnabled();
  expect(screen.getByRole("button", { name: "Request extraction" })).toBeEnabled();
  expect(posts("/ai/workflows/w1/commands")).toHaveLength(0);
});

test("a choice that lands after private recovery restored a pending extraction for the source isn't attached", async () => {
  serve(CONNECTED);
  const held = deferImport();
  const picker = await openPicker();
  fireEvent.click(await picker.findByRole("button", { name: USE }));
  await waitFor(() => expect(posts("/inbox/gmail/import")).toHaveLength(1));
  act(() => mockRecovery.onRestore({ title: "", sources: [], edits: {}, selectedUnitIds: [], attempts: { "generate:source1":
    { request_id: "r1", action: "generate", workflow_id: "w1", body: { request_id: "r1", action: "generate", payload: { source_slot_id: "source1", source_text: "Valencia, grain, 1" } } } } }));
  await act(async () => { held.land(); });
  expect(await picker.findByRole("alert")).toHaveTextContent("An extraction was requested for this source in the meantime, so nothing was attached.");
  expect(screen.queryByText(/: confirmed\./)).not.toBeInTheDocument();
});

test("a fast double click on a file imports it once", async () => {
  serve(CONNECTED);
  const held = deferImport();
  const picker = await openPicker();
  const use = await picker.findByRole("button", { name: USE });
  act(() => { fireEvent.click(use); fireEvent.click(use); });                  // both land before the button is redrawn
  await waitFor(() => expect(posts("/inbox/gmail/import")).toHaveLength(1));
  await act(async () => { held.land(); });
  expect(await screen.findByText(/feed-board\.jpg: confirmed\./)).toBeInTheDocument();
  expect(posts("/inbox/gmail/import")).toHaveLength(1);
});

test("Use and Request extraction pressed together: the extraction isn't sent while the part is importing", async () => {
  serve(CONNECTED);
  const held = deferImport();
  const picker = await openPicker();
  fireEvent.change(screen.getByLabelText("Source text for Feed board"), { target: { value: "Valencia, grain, 1" } });
  const use = await picker.findByRole("button", { name: USE });
  act(() => { fireEvent.click(use); fireEvent.click(screen.getByRole("button", { name: "Request extraction" })); });   // before any redraw
  await waitFor(() => expect(posts("/inbox/gmail/import")).toHaveLength(1));
  expect(posts("/ai/workflows/w1/commands")).toHaveLength(0);
  await act(async () => { held.land(); });
  expect(await screen.findByText(/feed-board\.jpg: confirmed\./)).toBeInTheDocument();
  expect(posts("/ai/workflows/w1/commands")).toHaveLength(0);
});

// What the server answers when the connection itself is the problem (core/inbox_gmail.py). One refusal, a stored
// token that can't be opened, leaves the stored status "active", so the guide goes by the refusal, not by a re-read.
const refused = (status, code, message) => ({ response: { status, data: { detail: { code, message } } } });
const RECONNECT = refused(409, "inbox_reconnect_required", "This Gmail connection can't be read here. Connect Gmail again.");
const GONE = refused(404, "inbox_not_connected", "Gmail is not connected.");

test.each([
  ["a search", "search", RECONNECT, "needs reconnecting before it can be searched", "Connect Gmail Again"],
  ["an import", "import", RECONNECT, "needs reconnecting before it can be searched", "Connect Gmail Again"],
  ["a search after Gmail was disconnected elsewhere", "search", GONE, "Inbox search needs your own permission", "Connect Gmail"],
  ["an import after Gmail was disconnected elsewhere", "import", GONE, "Inbox search needs your own permission", "Connect Gmail"],
])("when the connection is refused on %s, the guide offers the sign-in, takes the search away and says why, without reading again", async (_when, step, refusal, says, offers) => {
  serve(CONNECTED);
  api.post.mockImplementation(async (path) => {
    if (path === "/inbox/gmail/search" && step === "import") return { data: { messages: [MESSAGE] } };
    throw refusal;
  });
  render(<AiWorkflowPanel guidedMigration />);
  expect(await screen.findByTestId("migration-inbox")).toHaveTextContent("Gmail is connected");
  await openWorkflow();
  fireEvent.click(screen.getByRole("button", { name: "Search Gmail for Feed board" }));
  const picker = within(screen.getByRole("group", { name: "Search Gmail for Feed board" }));
  fireEvent.click(picker.getByRole("button", { name: "Search Gmail" }));
  if (step === "import") fireEvent.click(await picker.findByRole("button", { name: USE }));
  const note = screen.getByTestId("migration-inbox");
  expect(await within(note).findByRole("button", { name: offers })).toBeInTheDocument();
  expect(note).toHaveTextContent(says);
  expect(note).not.toHaveTextContent("Gmail is connected");
  expect(screen.queryByRole("group", { name: "Search Gmail for Feed board" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Search Gmail/ })).not.toBeInTheDocument();
  const line = screen.getByText(refusal.response.data.detail.message).closest("p");
  expect(line).toHaveAttribute("role", "status");                              // the editor's outcome line
  await waitFor(() => expect(line).toHaveFocus());                             // the control that was pressed is gone
  expect(api.get.mock.calls.filter(([path]) => path === "/inbox/gmail/capabilities")).toHaveLength(1);
  expect(screen.queryByText(/: confirmed\./)).not.toBeInTheDocument();
});

test("a refused search sent with Enter from a field leaves focus on the outcome line, not on the page body", async () => {
  serve(CONNECTED);
  api.post.mockImplementation(async () => { throw RECONNECT; });
  render(<AiWorkflowPanel guidedMigration />);
  await screen.findByTestId("migration-inbox");
  await openWorkflow();
  fireEvent.click(screen.getByRole("button", { name: "Search Gmail for Feed board" }));
  const senders = screen.getByLabelText("Senders for Feed board");
  expect(senders).toHaveFocus();
  fireEvent.submit(senders.closest("form"));                                   // Enter in the field: focus stays in it
  const line = (await screen.findByText(RECONNECT.response.data.detail.message)).closest("p");
  await waitFor(() => expect(line).toHaveFocus());
  expect(senders).not.toBeInTheDocument();
});

test.each([
  ["the switch is on but Gmail import isn't set up", { available: false, reason: "Gmail import is not configured.", can_connect: true, connection: { id: "inbox_1", account_email: "office@gmail.example", status: "active" } }],
  ["the person's role may no longer import", { ...CONNECTED, can_connect: false }],
])("when %s and a connection was made earlier, the guide doesn't say that no account is connected", async (_why, caps) => {
  serve(caps);
  render(<AiWorkflowPanel guidedMigration />);
  expect(await screen.findByText(/The Gmail connection made earlier/)).toHaveTextContent(
    "Inbox search is unavailable here. The Gmail connection made earlier (office@gmail.example) can't be searched from this guide. You can supply selected email text or screenshots yourself.");
  expect(screen.queryByText(/No email account is connected/)).not.toBeInTheDocument();
  expect(screen.queryByTestId("migration-inbox")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Connect Gmail/ })).not.toBeInTheDocument();
  await openWorkflow();
  expect(screen.queryByRole("button", { name: /Search Gmail/ })).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("if the page is still here a few seconds after leaving for Google, Connect Gmail can be pressed again and the place is kept", async () => {
  serve(ON);
  const assign = jest.fn(); const original = window.location;
  delete window.location; window.location = { ...original, assign };
  let timers; let cleared;
  try {
    api.post.mockResolvedValue({ data: { authorization_url: "https://accounts.google.com/o/oauth2/v2/auth?x=1" } });
    const view = render(<AiWorkflowPanel guidedMigration />);
    const connect = within(await screen.findByTestId("migration-inbox")).getByRole("button", { name: "Connect Gmail" });
    timers = jest.spyOn(window, "setTimeout"); cleared = jest.spyOn(window, "clearTimeout");   // watched only from here: no waiting query runs under them
    const armed = () => timers.mock.calls.map(([, wait], index) => (wait === 5000 ? index : -1)).filter((index) => index >= 0);
    await act(async () => { fireEvent.click(connect); });
    expect(assign).toHaveBeenCalledTimes(1);
    expect(connect).toBeDisabled();
    // The browser's "Leave site?" prompt was declined, so the page never left: five seconds on, the latch lets go.
    expect(armed()).toHaveLength(1);
    act(() => { timers.mock.calls[armed()[0]][0](); });
    expect(connect).toBeEnabled();
    expect(window.sessionStorage.getItem("equinesync.inbox_gmail.return")).toBe("migration");   // a slow departure still comes back here
    // Pressed again, then Back from Google shows the page as it was left: that release also stops the pending wait,
    // so it can't let go in the middle of a later start.
    await act(async () => { fireEvent.click(connect); });
    expect(assign).toHaveBeenCalledTimes(2); expect(armed()).toHaveLength(2);
    const second = timers.mock.results[armed()[1]].value;
    expect(cleared).not.toHaveBeenCalledWith(second);
    fireEvent(window, Object.assign(new Event("pageshow"), { persisted: true }));
    expect(cleared).toHaveBeenCalledWith(second);
    expect(connect).toBeEnabled();
    // Leaving the page (the guide goes away) stops a wait that is still pending.
    await act(async () => { fireEvent.click(connect); });
    expect(armed()).toHaveLength(3);
    const third = timers.mock.results[armed()[2]].value;
    view.unmount();
    expect(cleared).toHaveBeenCalledWith(third);
  } finally { timers?.mockRestore(); cleared?.mockRestore(); window.location = original; }
});

test("the search and one choice work under StrictMode: one import, one file", async () => {
  serve(CONNECTED);
  render(<React.StrictMode><AiWorkflowPanel guidedMigration /></React.StrictMode>);
  await screen.findByTestId("migration-inbox");
  await openWorkflow();
  fireEvent.click(screen.getByRole("button", { name: "Search Gmail for Feed board" }));
  const picker = within(screen.getByRole("group", { name: "Search Gmail for Feed board" }));
  fireEvent.click(picker.getByRole("button", { name: "Search Gmail" }));
  fireEvent.click(await picker.findByRole("button", { name: USE }));
  expect(await screen.findByText(/feed-board\.jpg: confirmed\./)).toBeInTheDocument();
  expect(posts("/inbox/gmail/search")).toHaveLength(1); expect(posts("/inbox/gmail/import")).toHaveLength(1);
});

test("an email's own text can be chosen, and a message with nothing to use says so", async () => {
  serve(CONNECTED);
  api.post.mockImplementation(async (path, body) => {
    if (path === "/inbox/gmail/search") return { data: { messages: [
      { message_id: "m2", sender: "vet@clinic.example", subject: "Feeding notes", date: "2026-10-21T10:00:00Z", parts: [{ part_id: "", kind: "body", mime_type: "text/plain", size: 512, importable: true }] },
      { message_id: "m3", sender: "vet@clinic.example", subject: "Empty", parts: [] }] } };
    if (path === "/inbox/gmail/import") return { data: { source: { id: "ai_src_4", source_type: body.source_type, status: "uploaded", mime_type: "text/plain" }, already_imported: false } };
    return { data: { workflow: current, command: { request_id: body.request_id, action: body.action, state: "completed" } } };
  });
  render(<AiWorkflowPanel guidedMigration />);
  await screen.findByTestId("migration-inbox");
  await openWorkflow();
  fireEvent.click(screen.getByRole("button", { name: "Search Gmail for Feed board" }));
  const picker = within(screen.getByRole("group", { name: "Search Gmail for Feed board" }));
  // The server refuses a search with no filter at all, so a search for messages without attachments names a sender.
  fireEvent.change(picker.getByLabelText("Senders for Feed board"), { target: { value: "vet@clinic.example" } });
  fireEvent.click(picker.getByLabelText("Only messages with attachments, for Feed board"));
  fireEvent.click(picker.getByRole("button", { name: "Search Gmail" }));
  expect(await picker.findByText("No attachment or plain text to use.")).toBeInTheDocument();
  expect(posts("/inbox/gmail/search")[0][1]).toEqual({ senders: ["vet@clinic.example"], after: null, before: null, has_attachment: false, subject_contains: null });
  expect(picker.getByRole("status")).toHaveTextContent("2 messages found; at most 25 are shown. Nothing is imported until you choose.");
  const useText = picker.getByRole("button", { name: "Use email text (Feeding notes) for Feed board" });
  expect(useText).toHaveTextContent(/^Use Email Text$/);
  fireEvent.click(useText);
  expect(await screen.findByText(/Email text: confirmed\./)).toHaveTextContent("Chosen from your Gmail");
  expect(posts("/inbox/gmail/import")).toEqual([["/inbox/gmail/import", { request_id: "imp-m2-body", message_id: "m2", part_id: "", source_type: "care_evidence" }]]);
});

test("closing the search by hand puts focus back on the button that opened it, and a search that finds nothing says so", async () => {
  serve(CONNECTED);
  api.post.mockImplementation(async () => ({ data: { messages: [] } }));
  render(<AiWorkflowPanel guidedMigration />);
  await screen.findByTestId("migration-inbox");
  await openWorkflow();
  fireEvent.click(screen.getByRole("button", { name: "Search Gmail for Feed board" }));
  const picker = within(screen.getByRole("group", { name: "Search Gmail for Feed board" }));
  expect(picker.getByLabelText("Senders for Feed board")).toHaveFocus();
  fireEvent.click(picker.getByRole("button", { name: "Search Gmail" }));
  expect(await picker.findByRole("status")).toHaveTextContent("No messages matched. Nothing was imported.");
  fireEvent.click(picker.getByRole("button", { name: "Close Gmail Search for Feed board" }));
  expect(screen.getByRole("button", { name: "Search Gmail for Feed board" })).toHaveFocus();
});

test("a Gmail choice replaces a file selected earlier: that file is never uploaded", async () => {
  serve(CONNECTED);
  render(<AiWorkflowPanel guidedMigration />);
  await screen.findByTestId("migration-inbox");
  await openWorkflow();
  fireEvent.change(screen.getByLabelText("File for Feed board"), { target: { files: [new File(["a,b"], "old-sheet.csv", { type: "text/csv" })] } });
  expect(screen.getByText(/old-sheet\.csv: selected\./)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Search Gmail for Feed board" }));
  const picker = within(screen.getByRole("group", { name: "Search Gmail for Feed board" }));
  fireEvent.click(picker.getByRole("button", { name: "Search Gmail" }));
  fireEvent.click(await picker.findByRole("button", { name: USE }));
  expect(await screen.findByText(/feed-board\.jpg: confirmed\./)).toBeInTheDocument();
  expect(screen.queryByText(/old-sheet\.csv/)).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Request extraction" }));
  await waitFor(() => expect(posts("/ai/workflows/w1/commands")).toHaveLength(1));
  expect(posts("/ai/workflows/w1/commands")[0][1].payload).toMatchObject({ source_id: "ai_src_1" });
  expect(api.post.mock.calls.map((call) => call[0]).filter((path) => path.startsWith("/ai/draft-jobs"))).toEqual([]);
});

test("an import answer that doesn't name the source it made is a failed import: nothing is attached", async () => {
  serve(CONNECTED);
  api.post.mockImplementation(async (path, body) => (path === "/inbox/gmail/search" ? { data: { messages: [MESSAGE] } }
    : { data: { source: { source_type: body.source_type, status: "uploaded" }, already_imported: false } }));   // no id
  const picker = await openPicker();
  fireEvent.change(screen.getByLabelText("Source text for Feed board"), { target: { value: "Valencia, grain, 1" } });
  fireEvent.click(await picker.findByRole("button", { name: USE }));
  expect(await picker.findByRole("alert")).toHaveTextContent("That part could not be imported from Gmail. Nothing was attached.");
  expect(screen.queryByText(/: confirmed\./)).not.toBeInTheDocument();
  expect(screen.getByLabelText("Source text for Feed board")).toHaveValue("Valencia, grain, 1");   // what was typed stays
});

test("a sign-in finished on Setup and later refused no longer reads as connected", async () => {
  serve(ON);
  api.post.mockImplementation(async (path) => {
    if (path === "/inbox/gmail/connect/complete") return { data: { connection: { id: "inbox_1", account_email: "office@gmail.example", status: "active" } } };
    throw GONE;                                                                // then Gmail was disconnected elsewhere
  });
  render(<AiWorkflowPanel guidedMigration />);
  const note = await screen.findByTestId("migration-inbox");
  // Google's return in the iOS app, as components/NativeGmailReturn.jsx hands it over: the sign-in started here.
  window.sessionStorage.setItem("equinesync.inbox_gmail.return", "migration");
  const finishHere = takeGmailFinisher();
  await act(async () => { await finishHere({ code: "abc", state: "s".repeat(20), error: null }); });
  expect(within(note).getByRole("status")).toHaveTextContent("Gmail is connected (read-only).");
  await openWorkflow();
  fireEvent.click(screen.getByRole("button", { name: "Search Gmail for Feed board" }));
  fireEvent.click(within(screen.getByRole("group", { name: "Search Gmail for Feed board" })).getByRole("button", { name: "Search Gmail" }));
  expect(await within(note).findByRole("button", { name: "Connect Gmail" })).toBeInTheDocument();
  expect(note).toHaveTextContent("Inbox search needs your own permission");
  expect(note).not.toHaveTextContent("Gmail is connected");
  expect(within(note).getByRole("status")).toBeEmptyDOMElement();
});

test.each(["receipt_review_required", "receipt_budget_exhausted"])("a restored Gmail receipt needs fresh destination review and %s reopens it", async errorCode => {
  current = workflow({ sources: [source({ source_type: "invoice" }),
    source({ id: "source2", client_id: "client2", source_type: "invoice", label: "Second receipt" })] });
  serve(CONNECTED);
  const get = api.get.getMockImplementation();
  const path = "/ai/receipt-intake/ai_src_mail";
  const choice = { barn_id: "barn-a", candidate_type: "invoice", destination_id: "draft_extraction", version: "a".repeat(64), manual_source_id: "ai_src_manual" };
  api.get.mockImplementation((url, config) => url === path ? Promise.resolve({ data: {
    barn_name: "Test Barn", choice, comparison: "exact_bytes", sources: [{ id: "ai_src_mail", origin: "gmail" }, { id: "ai_src_manual", origin: "manual" }],
  } }) : get(url, config));
  api.post.mockImplementation(async (url, body) => {
    if (url === path + "/confirm") return { data: choice };
    if (url === "/ai/workflows/w1/commands") return { data: { workflow: current, command: {
      action: body.action, request_id: body.request_id, state: "rejected", error_code: errorCode,
    } } };
    throw new Error(url);
  });
  render(<AiWorkflowPanel guidedMigration />);
  await screen.findByTestId("migration-inbox"); await openWorkflow();
  const attachment = { source_id: "ai_src_mail", origin: "gmail", manualSourceId: "ai_src_manual",
    name: "receipt.pdf", type: "application/pdf", status: "confirmed" };
  await act(async () => mockRecovery.onRestore({ workflowId: "w1", title: current.title,
    sources: [{ client_id: "client1", label: "Feed board", source_type: "invoice", attachment },
      { client_id: "client2", label: "Second receipt", source_type: "invoice", attachment }], edits: {}, selectedUnitIds: [], attempts: {} }));
  const first = within(screen.getByRole("region", { name: "Source Feed board" }));
  const second = within(screen.getByRole("region", { name: "Source Second receipt" }));
  expect(first.getByText("Request extraction")).toBeDisabled();
  fireEvent.click(first.getByText("Review Receipt Destination"));
  fireEvent.click(await first.findByText("Confirm Receipt Destination"));
  await waitFor(() => expect(first.getByText("Request extraction")).toBeEnabled());
  expect(second.getByText("Request extraction")).toBeDisabled();
  expect(mockRecovery.value.sources[0].attachment).toEqual(attachment);
  fireEvent.click(first.getByText("Request extraction"));
  expect(await first.findByText("Review Receipt Destination")).toBeVisible();
  expect(posts("/ai/workflows/w1/commands")[0][1].payload.receipt_review_version).toEqual(choice.version);
  expect(first.getByText("Request extraction")).toBeDisabled();
});
