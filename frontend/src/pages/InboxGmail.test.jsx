import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import InboxGmail, { InboxGmailCallback } from "./InboxGmail";
import InboxGmailEntry from "../components/InboxGmailEntry";
import { api } from "../lib/api";
import { importRequestId, parseSenders } from "../lib/inboxGmail";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), delete: jest.fn() } }));

const CAPS = { available: true, reason: null, can_connect: true, recurrence_job_enabled: true, limits: { max_results: 25 } };
const CONN = { id: "inbox_1", account_email: "office@gmail.example", status: "active",
  recurrence: { enabled: false, state: "off", filters: null } };
const MESSAGE = { message_id: "m1", sender: "billing@hayco.example", subject: "Invoice 1", date: "2026-10-20T10:00:00Z",
  parts: [
    { part_id: "1", kind: "attachment", filename: "invoice.pdf", mime_type: "application/pdf", size: 2048, importable: true, imported_source_id: null },
    { part_id: "2", kind: "attachment", filename: "archive.zip", mime_type: "application/zip", size: 99, importable: false, reason: "This file type can't be imported." },
  ] };

function Where() { const l = useLocation(); return <p data-testid="where">{l.pathname}</p>; }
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
    expect(api.post).toHaveBeenCalledWith("/inbox/gmail/connect/start");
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
  expect(screen.queryByRole("button", { name: "Import archive.zip" })).not.toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Import invoice.pdf as"), { target: { value: "service_invoice" } });
  fireEvent.click(screen.getByRole("button", { name: "Import invoice.pdf" }));
  await screen.findByText(/Imported as a private AI source/);
  expect(api.post).toHaveBeenCalledWith("/inbox/gmail/import", { request_id: "imp-m1-1", message_id: "m1", part_id: "1", source_type: "service_invoice" });
  fireEvent.click(screen.getByRole("button", { name: "Create AI draft" }));
  await screen.findByText(/Draft started/);
  expect(api.post).toHaveBeenLastCalledWith("/ai/draft-jobs", { idempotency_key: "inbox-ai_src_1", source_type: "service_invoice", source_id: "ai_src_1" });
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

test("callback completes once, clears the code from the address and returns home", async () => {
  const replace = jest.spyOn(window.history, "replaceState");
  api.post.mockResolvedValue({ data: { connection: CONN } });
  serve({ ...CAPS, connection: CONN });
  renderAt(<InboxGmail />, `/settings/inbox/gmail/callback?code=abc&state=${"s".repeat(20)}`);
  await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/settings/inbox/gmail"));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post.mock.calls[0][0]).toBe("/inbox/gmail/connect/complete");
  expect(replace).toHaveBeenCalled();
  expect(replace.mock.calls[0][2]).not.toMatch(/code=/);
  expect(await screen.findByText("Gmail is connected (read-only).")).toBeInTheDocument();
  replace.mockRestore();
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
