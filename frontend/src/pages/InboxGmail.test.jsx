import React, { StrictMode } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import InboxGmail, { InboxGmailCallback } from "./InboxGmail";
import InboxGmailEntry from "../components/InboxGmailEntry";
import { api } from "../lib/api";
import { draftKey, importRequestId, parseSenders } from "../lib/inboxGmail";
import { redactOAuthUrl } from "../monitoring";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), delete: jest.fn() } }));

const CAPS = { available: true, reason: null, can_connect: true, recurrence_job_enabled: true, limits: { max_results: 25 } };
const CONN = { id: "inbox_1", account_email: "office@gmail.example", status: "active",
  recurrence: { enabled: false, state: "off", filters: null } };
const MESSAGE = { message_id: "m1", sender: "billing@hayco.example", subject: "Invoice 1", date: "2026-10-20T10:00:00Z",
  parts: [
    { part_id: "1", kind: "attachment", filename: "invoice.pdf", mime_type: "application/pdf", size: 2048, importable: true, imported_source_id: null },
    { part_id: "2", kind: "attachment", filename: "archive.zip", mime_type: "application/zip", size: 99, importable: false, reason: "This file type can't be imported." },
  ] };

function Where() { const l = useLocation(); return <p data-testid="where">{l.pathname}{l.search}</p>; }
const renderAt = (ui, path = "/settings/inbox/gmail") => render(
  <MemoryRouter initialEntries={[path]}>
    <Routes>
      <Route path="/settings/inbox/gmail" element={<>{ui}<Where /></>} />
      <Route path="/settings/inbox/gmail/callback" element={<><InboxGmailCallback /><Where /></>} />
      <Route path="*" element={<>{ui}<Where /></>} />
    </Routes>
  </MemoryRouter>);
const serve = (caps, extra = {}) => api.get.mockImplementation(async (url) => {
  if (url === "/inbox/gmail/capabilities") return { data: caps };
  if (url === "/inbox/gmail/candidates") return { data: { candidates: extra.candidates || [] } };
  throw new Error(`Unexpected GET ${url}`);
});

beforeEach(() => { jest.clearAllMocks(); });

test("off or unknown: says why, offers the upload path and makes no other request", async () => {
  serve({ available: false, reason: "Gmail import is not switched on in this environment." });
  renderAt(<InboxGmail />);
  expect(await screen.findByText(/not switched on/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /connect gmail/i })).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: "AI drafts" })).toHaveAttribute("href", "/ai-automation");
  expect(api.get).toHaveBeenCalledTimes(1); expect(api.post).not.toHaveBeenCalled();
});

test("a capabilities failure is treated as unavailable", async () => {
  api.get.mockRejectedValue(new Error("network"));
  renderAt(<InboxGmail />);
  expect(await screen.findByText(/Gmail import is unavailable here/)).toBeInTheDocument();
});

test("connect sends the person to Google's sign-in", async () => {
  serve({ ...CAPS, connection: null });
  const assign = jest.fn();
  const original = window.location;
  delete window.location; window.location = { ...original, assign };
  try {
    api.post.mockResolvedValue({ data: { authorization_url: "https://accounts.google.com/o/oauth2/v2/auth?x=1" } });
    renderAt(<InboxGmail />);
    fireEvent.click(await screen.findByRole("button", { name: "Connect Gmail" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://accounts.google.com/o/oauth2/v2/auth?x=1"));
    expect(api.post).toHaveBeenCalledWith("/inbox/gmail/connect/start", { client: "web" });
  } finally { window.location = original; }
});

test("a role that can't create drafts is not offered a connection", async () => {
  serve({ ...CAPS, can_connect: false, connection: null });
  renderAt(<InboxGmail />);
  expect(await screen.findByText(/Your role can't import/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Connect Gmail" })).not.toBeInTheDocument();
});

test("search sends structured filters; import and draft use stable attempt ids", async () => {
  serve({ ...CAPS, connection: CONN });
  api.post.mockImplementation(async (url, body) => {
    if (url === "/inbox/gmail/search") return { data: { messages: [MESSAGE] } };
    if (url === "/inbox/gmail/import") return { data: { source: { id: "ai_src_1", source_type: body.source_type }, already_imported: false } };
    if (url === "/ai/draft-jobs") return { data: { job: { id: "job1" } } };
    throw new Error(url);
  });
  renderAt(<InboxGmail />);
  fireEvent.change(await screen.findByLabelText(/Senders \(addresses/), { target: { value: "billing@hayco.example, @feed.example" } });
  fireEvent.change(screen.getByLabelText("Subject words"), { target: { value: "invoice" } });
  fireEvent.click(screen.getByRole("button", { name: "Search Gmail" }));
  await screen.findByText("Invoice 1");
  expect(api.post).toHaveBeenCalledWith("/inbox/gmail/search", { senders: ["billing@hayco.example", "@feed.example"],
    after: null, before: null, has_attachment: true, subject_contains: "invoice" });
  expect(screen.getByText("This file type can't be imported.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Import archive.zip (Invoice 1)" })).not.toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Import invoice.pdf (Invoice 1) as"), { target: { value: "service_invoice" } });
  fireEvent.click(screen.getByRole("button", { name: "Import invoice.pdf (Invoice 1)" }));
  await screen.findByText(/Imported as a private AI source/);
  expect(api.post).toHaveBeenCalledWith("/inbox/gmail/import", { request_id: "imp-m1-1", message_id: "m1", part_id: "1", source_type: "service_invoice" });
  fireEvent.click(screen.getByRole("button", { name: "Create AI draft from invoice.pdf (Invoice 1)" }));
  await screen.findByText(/Draft started/);
  expect(api.post).toHaveBeenLastCalledWith("/ai/draft-jobs", { idempotency_key: "inbox-0-ai_src_1", source_type: "service_invoice", source_id: "ai_src_1" });
});

test("the daily check needs a sender and shows why it paused", async () => {
  serve({ ...CAPS, connection: { ...CONN, recurrence: { enabled: true, state: "paused", paused_reason: "barn_membership_ended",
    filters: { senders: ["@hayco.example"], subject_contains: null }, last_truncated: true } } });
  api.put.mockResolvedValue({ data: {} });
  renderAt(<InboxGmail />);
  expect(await screen.findByText(/Paused because you're no longer a member/)).toBeInTheDocument();
  expect(screen.getByText(/More messages matched/)).toBeInTheDocument();
  const senders = screen.getByLabelText("Senders to watch");
  expect(senders).toHaveValue("@hayco.example");
  fireEvent.change(senders, { target: { value: "" } });
  expect(screen.getByRole("button", { name: "Turn on daily check" })).toBeDisabled();
  fireEvent.change(senders, { target: { value: "@hayco.example; vet@clinic.example" } });
  fireEvent.click(screen.getByRole("button", { name: "Turn on daily check" }));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/inbox/gmail/recurrence",
    { enabled: true, senders: ["@hayco.example", "vet@clinic.example"], subject_contains: null, has_attachment: true }));
});

test("disconnect asks first and reports whether Google confirmed", async () => {
  serve({ ...CAPS, connection: CONN });
  const confirm = jest.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
  api.delete.mockResolvedValue({ data: { disconnected: true, revocation_confirmed: false } });
  renderAt(<InboxGmail />);
  fireEvent.click(await screen.findByRole("button", { name: "Disconnect Gmail" }));
  expect(api.delete).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Disconnect Gmail" }));
  expect(await screen.findByText(/Google did not confirm removing access/)).toBeInTheDocument();
  confirm.mockRestore();
});

test("callback completes once under StrictMode, clears the code from the router address and returns home", async () => {
  api.post.mockResolvedValue({ data: { connection: CONN } });
  serve({ ...CAPS, connection: CONN });
  render(<StrictMode><MemoryRouter initialEntries={[`/settings/inbox/gmail/callback?code=abc&state=${"s".repeat(20)}`]}>
    <Routes>
      <Route path="/settings/inbox/gmail" element={<><InboxGmail /><Where /></>} />
      <Route path="/settings/inbox/gmail/callback" element={<><InboxGmailCallback /><Where /></>} />
    </Routes></MemoryRouter></StrictMode>);
  await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent(/^\/settings\/inbox\/gmail$/));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post.mock.calls[0]).toEqual(["/inbox/gmail/connect/complete", { code: "abc", state: "s".repeat(20) }]);
  expect(await screen.findByText("Gmail is connected (read-only).")).toBeInTheDocument();
});

test("a second return to the callback page already on screen is handled too", async () => {
  api.post.mockResolvedValue({ data: { connection: CONN } });
  serve({ ...CAPS, connection: CONN });
  let go = null;
  function Nav() { go = useNavigate(); return null; }
  render(<StrictMode><MemoryRouter initialEntries={["/settings/inbox/gmail/callback?error=access_denied"]}>
    <Nav />
    <Routes>
      <Route path="/settings/inbox/gmail" element={<><InboxGmail /><Where /></>} />
      <Route path="/settings/inbox/gmail/callback" element={<><InboxGmailCallback /><Where /></>} />
    </Routes></MemoryRouter></StrictMode>);
  expect(await screen.findByText(/didn't allow access/)).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
  act(() => go(`/settings/inbox/gmail/callback?code=c2&state=${"t".repeat(20)}`));
  await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent(/^\/settings\/inbox\/gmail$/));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post.mock.calls[0]).toEqual(["/inbox/gmail/connect/complete", { code: "c2", state: "t".repeat(20) }]);
});

test("a callback without a code clears the address and calls nothing", async () => {
  renderAt(<InboxGmail />, "/settings/inbox/gmail/callback?state=only");
  expect(await screen.findByText(/didn't finish/)).toBeInTheDocument();
  expect(screen.getByTestId("where")).toHaveTextContent(/^\/settings\/inbox\/gmail\/callback$/);
  expect(api.post).not.toHaveBeenCalled();
});

test("a callback the server refuses shows its message, not an object", async () => {
  api.post.mockRejectedValue({ response: { data: { detail: { code: "inbox_state_invalid", message: "This Gmail sign-in has expired." } } } });
  renderAt(<InboxGmail />, `/settings/inbox/gmail/callback?code=abc&state=${"s".repeat(20)}`);
  expect(await screen.findByText("This Gmail sign-in has expired.")).toBeInTheDocument();
});

test("a refused Google sign-in connects nothing and calls no API", async () => {
  renderAt(<InboxGmail />, "/settings/inbox/gmail/callback?error=access_denied");
  expect(await screen.findByText(/didn't allow access/)).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("the AI page entry appears only where the feature is available to this person", async () => {
  serve({ ...CAPS, connection: null });
  const { unmount } = render(<MemoryRouter><InboxGmailEntry /></MemoryRouter>);
  expect(await screen.findByRole("link", { name: "Import from Gmail" })).toHaveAttribute("href", "/settings/inbox/gmail");
  unmount();
  serve({ ...CAPS, can_connect: false });
  render(<MemoryRouter><InboxGmailEntry /></MemoryRouter>);
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(screen.queryByRole("link", { name: "Import from Gmail" })).not.toBeInTheDocument();
});

test("helpers keep attempt ids stable and split sender lists", () => {
  expect(importRequestId("m1", "")).toBe("imp-m1-body");
  expect(parseSenders(" a@b.example,@c.example ;d@e.example ")).toEqual(["a@b.example", "@c.example", "d@e.example"]);
});

test("an already-imported part can still become a draft: the source is fetched again first", async () => {
  serve({ ...CAPS, connection: CONN });
  const imported = { ...MESSAGE, parts: [{ ...MESSAGE.parts[0], imported_source_id: "ai_src_9" }] };
  api.post.mockImplementation(async (url) => {
    if (url === "/inbox/gmail/search") return { data: { messages: [imported] } };
    if (url === "/inbox/gmail/import") return { data: { source: { id: "ai_src_9", source_type: "care_evidence" }, already_imported: true } };
    if (url === "/ai/draft-jobs") return { data: { job: { id: "j", status: "running" } } };
    throw new Error(url);
  });
  renderAt(<InboxGmail />);
  fireEvent.change(await screen.findByLabelText(/Senders \(addresses/), { target: { value: "@hayco.example" } });
  fireEvent.click(screen.getByRole("button", { name: "Search Gmail" }));
  fireEvent.click(await screen.findByRole("button", { name: "Create AI draft from invoice.pdf (Invoice 1)" }));
  await screen.findByText(/Draft started/);
  expect(api.post.mock.calls.map((c) => c[0])).toEqual(["/inbox/gmail/search", "/inbox/gmail/import", "/ai/draft-jobs"]);
  expect(api.post.mock.calls[2][1]).toEqual({ idempotency_key: draftKey("ai_src_9", 0), source_type: "care_evidence", source_id: "ai_src_9" });
});

test("a replayed failed draft is reported and the next try uses a new key", async () => {
  serve({ ...CAPS, connection: CONN });
  let drafts = 0;
  api.post.mockImplementation(async (url, body) => {
    if (url === "/inbox/gmail/search") return { data: { messages: [MESSAGE] } };
    if (url === "/inbox/gmail/import") return { data: { source: { id: "ai_src_1", source_type: body.source_type }, already_imported: false } };
    if (url === "/ai/draft-jobs") { drafts += 1; return { data: drafts === 1 ? { job: { status: "extraction_failed" }, create_replayed: true } : { job: { status: "running" } } }; }
    throw new Error(url);
  });
  renderAt(<InboxGmail />);
  fireEvent.change(await screen.findByLabelText(/Senders \(addresses/), { target: { value: "@hayco.example" } });
  fireEvent.click(screen.getByRole("button", { name: "Search Gmail" }));
  fireEvent.click(await screen.findByRole("button", { name: "Import invoice.pdf (Invoice 1)" }));
  const create = await screen.findByRole("button", { name: "Create AI draft from invoice.pdf (Invoice 1)" });
  fireEvent.click(create);
  expect(await screen.findByText(/did not finish/)).toBeInTheDocument();
  expect(screen.queryByText(/Draft started/)).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Create AI draft from invoice.pdf (Invoice 1)" }));
  await screen.findByText(/Draft started/);
  const keys = api.post.mock.calls.filter((c) => c[0] === "/ai/draft-jobs").map((c) => c[1].idempotency_key);
  expect(keys).toEqual(["inbox-0-ai_src_1", "inbox-1-ai_src_1"]);
});

test("a fast double click imports once", async () => {
  serve({ ...CAPS, connection: CONN });
  let release;
  api.post.mockImplementation((url, body) => {
    if (url === "/inbox/gmail/search") return Promise.resolve({ data: { messages: [MESSAGE] } });
    return new Promise((resolve) => { release = () => resolve({ data: { source: { id: "s", source_type: body.source_type }, already_imported: false } }); });
  });
  renderAt(<InboxGmail />);
  fireEvent.change(await screen.findByLabelText(/Senders \(addresses/), { target: { value: "@hayco.example" } });
  fireEvent.click(screen.getByRole("button", { name: "Search Gmail" }));
  const importButton = await screen.findByRole("button", { name: "Import invoice.pdf (Invoice 1)" });
  fireEvent.click(importButton); fireEvent.click(importButton);
  release();
  await screen.findByText(/Imported as a private AI source/);
  expect(api.post.mock.calls.filter((c) => c[0] === "/inbox/gmail/import")).toHaveLength(1);
});

test("an imported daily-check result can't be dismissed", async () => {
  serve({ ...CAPS, connection: CONN }, { candidates: [{ ...MESSAGE, id: "cand-1" }] });
  api.post.mockImplementation(async (url, body) => ({ data: { source: { id: "s", source_type: body.source_type }, already_imported: false } }));
  renderAt(<InboxGmail />);
  expect(await screen.findByRole("button", { name: "Dismiss Invoice 1" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Import invoice.pdf (Invoice 1)" }));
  await screen.findByText(/Imported as a private AI source/);
  expect(screen.queryByRole("button", { name: "Dismiss Invoice 1" })).not.toBeInTheDocument();
});

test("a connection can be removed while the feature is unavailable", async () => {
  serve({ available: false, reason: "Gmail import is switched on but not configured here.", connection: CONN });
  jest.spyOn(window, "confirm").mockReturnValue(true);
  api.delete.mockResolvedValue({ data: { disconnected: true, revocation_confirmed: null } });
  renderAt(<InboxGmail />);
  fireEvent.click(await screen.findByRole("button", { name: "Disconnect Gmail" }));
  await waitFor(() => expect(api.delete).toHaveBeenCalledWith("/inbox/gmail/connection"));
  window.confirm.mockRestore();
});

test("a daily check on a connection that needs reconnecting can still be turned off", async () => {
  serve({ ...CAPS, connection: { ...CONN, status: "needs_reconnect",
    recurrence: { enabled: true, state: "paused", paused_reason: "needs_reconnect", filters: { senders: ["@hayco.example"] } } } });
  api.put.mockResolvedValue({ data: {} });
  renderAt(<InboxGmail />);
  fireEvent.click(await screen.findByRole("button", { name: "Turn off daily check" }));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/inbox/gmail/recurrence", expect.objectContaining({ enabled: false })));
  expect(screen.queryByRole("button", { name: "Turn on daily check" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Search Gmail" })).not.toBeInTheDocument();
});

test("sign-in goes only to Google", async () => {
  serve({ ...CAPS, connection: null });
  api.post.mockResolvedValue({ data: { authorization_url: "https://evil.example/oauth" } });
  renderAt(<InboxGmail />);
  fireEvent.click(await screen.findByRole("button", { name: "Connect Gmail" }));
  expect(await screen.findByText("Gmail sign-in could not be started.")).toBeInTheDocument();
});

test("monitoring drops the sign-in code and state from callback addresses", () => {
  expect(redactOAuthUrl("https://www.equine-sync.com/settings/inbox/gmail/callback?code=abc&state=x")).toBe("https://www.equine-sync.com/settings/inbox/gmail/callback");
  expect(redactOAuthUrl("/settings/inbox/gmail/callback?code=abc")).toBe("/settings/inbox/gmail/callback");
  expect(redactOAuthUrl("/billing?session=1")).toBe("/billing?session=1");
});

// FF-40-R002: the importer opens the exact PDF the import kept, before any draft. The real openProtectedFile runs: one
// private GET of the bytes, saved as imported.pdf; the page keeps the attachment's original label.
const ORIGINAL = "/inbox/gmail/imports/ai_src_1/original";
const RECEIPT = "%PDF-1.4 synthetic receipt";
function servePdf(extra = {}) {
  api.get.mockImplementation(async (url, config) => {
    if (url === "/inbox/gmail/capabilities") return { data: { ...CAPS, connection: CONN } };
    if (url === "/inbox/gmail/candidates") return { data: { candidates: [] } };
    if (url.endsWith("/original")) {
      if (extra.refuse) throw Object.assign(new Error("refused"), { response: { status: 404, data: new Blob(["{}"]) } });
      expect(config).toEqual({ responseType: "blob" });
      return { data: new Blob([extra.receipt || RECEIPT], { type: "application/pdf" }) };
    }
    throw new Error(`Unexpected GET ${url}`);
  });
}
// jsdom 16 has no Blob.text(); FileReader reads the bytes the page was handed.
const readBlob = (blob) => new Promise((resolve) => { const reader = new FileReader(); reader.onload = () => resolve(reader.result); reader.readAsText(blob); });
function catchDownloads() {
  const saved = [];
  URL.createObjectURL = jest.fn((blob) => { saved.push({ blob }); return "blob:receipt"; });
  URL.revokeObjectURL = jest.fn();
  anchorClick = jest.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function click() {
    Object.assign(saved[saved.length - 1], { href: this.getAttribute("href"), name: this.download });
  });
  return saved;
}
async function importPdf(message = MESSAGE) {
  api.post.mockImplementation(async (url, body) => {
    if (url === "/inbox/gmail/search") return { data: { messages: [message] } };
    if (url === "/inbox/gmail/import") return { data: { source: { id: "ai_src_1", source_type: body.source_type }, already_imported: false } };
    throw new Error(url);
  });
  renderAt(<InboxGmail />);
  fireEvent.change(await screen.findByLabelText(/Senders \(addresses/), { target: { value: "@hayco.example" } });
  fireEvent.click(screen.getByRole("button", { name: "Search Gmail" }));
}

// Only what these tests replace is put back; the module mocks above keep their per-test setup.
let anchorClick = null;
afterEach(() => { anchorClick?.mockRestore(); anchorClick = null; delete URL.createObjectURL; delete URL.revokeObjectURL; });

test("the importer opens the imported PDF before any draft: one private read, nothing posted", async () => {
  servePdf(); const saved = catchDownloads();
  await importPdf();
  expect(screen.queryByRole("button", { name: /Open the imported PDF/ })).not.toBeInTheDocument();   // not before import
  fireEvent.click(await screen.findByRole("button", { name: "Import invoice.pdf (Invoice 1)" }));
  fireEvent.click(await screen.findByRole("button", { name: "Open the imported PDF invoice.pdf (Invoice 1)" }));
  await waitFor(() => expect(saved).toHaveLength(1));
  expect(api.get).toHaveBeenCalledWith(ORIGINAL, { responseType: "blob" });
  expect(await readBlob(saved[0].blob)).toBe(RECEIPT);
  expect(saved[0]).toMatchObject({ href: "blob:receipt", name: "imported.pdf" });
  expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:receipt");
  expect(api.post.mock.calls.map((c) => c[0])).toEqual(["/inbox/gmail/search", "/inbox/gmail/import"]);   // no draft
  expect(screen.getByRole("button", { name: "Create AI draft from invoice.pdf (Invoice 1)" })).toBeEnabled();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("a PDF labelled receipt.txt keeps its visible name and downloads as imported.pdf", async () => {
  const receipt = require("fs").readFileSync(require.resolve("./__fixtures__/synthetic-hay-receipt.pdf"), "ascii");
  servePdf({ receipt });
  const saved = catchDownloads();
  const part = { ...MESSAGE.parts[0], filename: "receipt.txt", size: receipt.length };
  await importPdf({ ...MESSAGE, parts: [part] });
  fireEvent.click(await screen.findByRole("button", { name: "Import receipt.txt (Invoice 1)" }));
  fireEvent.click(await screen.findByRole("button", { name: "Open the imported PDF receipt.txt (Invoice 1)" }));
  await waitFor(() => expect(saved).toHaveLength(1));
  expect(screen.getByText("receipt.txt", { selector: "p" })).toBeVisible();
  expect(saved[0].name).toBe("imported.pdf");
  expect(saved[0].blob.type).toBe("application/pdf");
  expect(await readBlob(saved[0].blob)).toBe(receipt);
});

test("an already-imported PDF opens without importing again; text and other files offer no PDF to open", async () => {
  servePdf(); const saved = catchDownloads();
  const imported = { ...MESSAGE, parts: [{ ...MESSAGE.parts[0], imported_source_id: "ai_src_1" },
    { part_id: "", kind: "body", filename: "", mime_type: "text/plain", size: 40, importable: true, imported_source_id: "ai_src_2" },
    { part_id: "3", kind: "attachment", filename: "photo.png", mime_type: "image/png", size: 900, importable: true, imported_source_id: "ai_src_3" }] };
  await importPdf(imported);
  fireEvent.click(await screen.findByRole("button", { name: "Open the imported PDF invoice.pdf (Invoice 1)" }));
  await waitFor(() => expect(saved).toHaveLength(1));
  expect(api.get).toHaveBeenCalledWith(ORIGINAL, { responseType: "blob" });
  expect(screen.getAllByRole("button", { name: /Open the imported PDF/ })).toHaveLength(1);
  expect(api.post.mock.calls.map((c) => c[0])).toEqual(["/inbox/gmail/search"]);
});

test("a refused open says nothing about the file and changes nothing", async () => {
  servePdf({ refuse: true }); const saved = catchDownloads();
  await importPdf();
  fireEvent.click(await screen.findByRole("button", { name: "Import invoice.pdf (Invoice 1)" }));
  fireEvent.click(await screen.findByRole("button", { name: "Open the imported PDF invoice.pdf (Invoice 1)" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The imported PDF couldn't be opened here. Nothing was changed.");
  expect(saved).toHaveLength(0);
  expect(api.post.mock.calls.map((c) => c[0])).toEqual(["/inbox/gmail/search", "/inbox/gmail/import"]);
  expect(screen.getByRole("button", { name: "Create AI draft from invoice.pdf (Invoice 1)" })).toBeEnabled();
});

test.each(["receipt_review_required", "receipt_budget_exhausted"])("a newly imported receipt requires destination confirmation and reopens for %s", async errorCode => {
  const choice = { barn_id: "barn-a", destination_id: "draft_extraction", candidate_type: "invoice",
    manual_source_id: "manual-copy", version: "a".repeat(64) };
  servePdf();
  const get = api.get.getMockImplementation();
  const path = "/ai/receipt-intake/ai_src_1";
  api.get.mockImplementation((url, config) => url === path ? Promise.resolve({ data: {
    choice, barn_name: "Synthetic Hay Barn", comparison: "exact_bytes",
    sources: [{ id: "ai_src_1", origin: "gmail" }, { id: "manual-copy", origin: "manual" }],
  } }) : get(url, config));
  await importPdf();
  api.post.mockImplementation(async url => {
    if (url === "/inbox/gmail/import") return { data: { source: { id: "ai_src_1", source_type: "invoice", receipt_review_required: true } } };
    if (url === path + "/confirm") return { data: { ...choice, source_id: "ai_src_1" } };
    throw new Error("Unexpected downstream call");
  });
  fireEvent.click(await screen.findByRole("button", { name: "Import invoice.pdf (Invoice 1)" }));
  fireEvent.click(await screen.findByText("Review receipt destination"));
  expect(await screen.findByText(/identical content/)).toBeVisible();
  expect(screen.queryByRole("button", { name: /Create AI draft/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Confirm receipt destination" }));
  expect(await screen.findByRole("button", { name: /Create AI draft/ })).toBeEnabled();
  expect(api.post.mock.calls.map(([url]) => url)).toEqual(["/inbox/gmail/search", "/inbox/gmail/import", path + "/confirm"]);
  api.post.mockRejectedValueOnce({ response: { data: { detail: { code: errorCode } } } });
  fireEvent.click(screen.getByRole("button", { name: /Create AI draft/ }));
  expect(await screen.findByText("Review receipt destination")).toBeVisible();
  expect(api.post).toHaveBeenLastCalledWith("/ai/draft-jobs", expect.objectContaining({ receipt_review_version: choice.version }));
  expect(screen.queryByRole("button", { name: /Create AI draft/ })).toBeNull();
});

test.each([
  ["pre-feature job", null, "ready"],
  ["superseded confirmation", "a".repeat(64), "ready"],
  ["unrelated receipt", null, "unrelated"],
  ["indeterminate outcome", null, "unknown"],
  ["unavailable receipt", null, "missing"],
  ["definite failure", null, "failed"],
  ["removed output", null, "removed"],
])("reload and reconfirmation recovers the earlier request safely: %s", async (_, oldVersion, outcome) => {
  const sourceId = "ai_src_1";
  const path = `/ai/receipt-intake/${sourceId}`;
  const key = draftKey(sourceId, 0);
  const read = `/ai/draft-jobs/create-receipts/${key}`;
  const imported = { ...MESSAGE, parts: [{ ...MESSAGE.parts[0], imported_source_id: sourceId }] };
  const conflict = { response: { status: 409, data: { detail: { code: "create_request_conflict" } } } };
  let version = oldVersion;
  let earlier;
  let creations = 0;
  const choice = () => ({ barn_id: "barn-a", candidate_type: "invoice", destination_id: "draft_extraction", version });
  serve({ ...CAPS, connection: CONN });
  const get = api.get.getMockImplementation();
  api.get.mockImplementation(async url => {
    if (url === path) return { data: { barn_name: "Synthetic Hay Barn", choice: choice(), sources: [{ id: sourceId, origin: "gmail" }], comparison: "no_match" } };
    if (url === read) {
      if (outcome === "missing") throw new Error("Receipt unavailable");
      const status = { failed: "extraction_failed", unknown: "extraction_outcome_unknown" }[outcome] || "draft_ready";
      return { data: { job: { ...earlier.job, status, output_removed: outcome === "removed",
        source_id: outcome === "unrelated" ? "second-source" : sourceId } } };
    }
    return get(url);
  });
  api.post.mockImplementation(async (url, body) => {
    if (url === "/inbox/gmail/search") return { data: { messages: [imported] } };
    if (url === "/inbox/gmail/import") return { data: { already_imported: true, source: { id: sourceId, source_type: "invoice", receipt_review_required: Boolean(version) } } };
    if (url === path + "/confirm") return { data: { ...choice(), source_id: sourceId } };
    if (url !== "/ai/draft-jobs") throw new Error(url);
    if (earlier) {
      expect(body.idempotency_key).toBe(key);
      expect(body.receipt_review_version).not.toBe(earlier.version);
      throw conflict;
    }
    creations += 1;
    earlier = { version: body.receipt_review_version, job: { id: "job-private-receipt", source_id: body.source_id,
      source_type: body.source_type, requested_output: "draft_extraction", status: "draft_ready" } };
    return { data: { job: earlier.job } };
  });
  async function openAndSubmit() {
    const page = renderAt(<InboxGmail />);
    fireEvent.change(await screen.findByLabelText(/Senders \(addresses/), { target: { value: "@hayco.example" } });
    fireEvent.click(screen.getByRole("button", { name: "Search Gmail" }));
    fireEvent.click(await screen.findByRole("button", { name: /Create AI draft/ }));
    if (version) {
      fireEvent.click(await screen.findByText("Review receipt destination"));
      fireEvent.click(await screen.findByText("Confirm receipt destination"));
      fireEvent.click(await screen.findByRole("button", { name: /Create AI draft/ }));
    }
    return page;
  }
  const page = await openAndSubmit();
  await screen.findByText(/Draft started/);
  page.unmount();
  version = "b".repeat(64);
  await openAndSubmit();
  if (outcome === "ready") {
    expect(await screen.findByText(/A draft for this file was already started/)).toBeVisible();
  } else if (outcome === "failed") {
    expect(await screen.findByText(/earlier draft attempt failed/)).toBeVisible();
    expect(screen.getByRole("button", { name: /Create AI draft/ })).toBeEnabled();
  } else if (outcome === "removed") {
    expect(await screen.findByText("The earlier draft output was removed.")).toBeVisible();
    expect(screen.queryByRole("button", { name: /Create AI draft/ })).toBeNull();
    expect(screen.queryByRole("link", { name: /Review it in AI drafts/ })).toBeNull();
  } else {
    fireEvent.click(await screen.findByText("Check earlier draft receipt"));
    expect(screen.queryByRole("button", { name: /Create AI draft/ })).toBeNull();
    await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === read)).toHaveLength(2));
    expect(screen.queryByText(/A draft for this file was already started/)).toBeNull();
  }
  expect(api.get).toHaveBeenCalledWith(read);
  expect(api.post.mock.calls.filter(([url]) => url === "/ai/draft-jobs")).toHaveLength(2);
  expect(creations).toBe(1);
});
