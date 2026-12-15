// FF-26-R006, the recipient's side: GET /me/document-handoffs, in the shape core/provider_document_handoffs returns.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { toast } from "sonner";
import DocumentHandoffsReceived from "./DocumentHandoffsReceived";
import { api } from "../lib/api";
import { openProtectedFile } from "../lib/openProtectedFile";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
const mockContext = { capture: () => () => true, requestConfig: {}, locked: false };
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "o1", role: "horse_owner" } }) }));
jest.mock("../lib/openProtectedFile", () => ({ openProtectedFile: jest.fn() }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const READ = "/me/document-handoffs";
const handoff = (over = {}) => ({
  id: "pdh1", horse_id: "h1", horse_name: "Comet", provider_user_id: "p1", provider_name: "Dr Vale",
  purpose: "care_instructions", purpose_note: "Box rest for a week", created_at: "2026-12-08T10:00:00+00:00",
  documents: [{ id: "d1", kind: "vet_report", title: "Lameness work-up", filename: "workup.pdf", mime_type: "application/pdf", byte_size: 1200,
    uploaded_at: "2026-12-08T09:30:00+00:00" }],
  ...over,
});
// With no words of its own, a status carries the body the server (or the gateway in front of it) sends with it.
const BODY = { 401: { detail: "Session ended" }, 403: { detail: "Email not verified" }, 404: { detail: "Not found" },
  500: "Internal Server Error", 502: "<html><body><h1>502 Bad Gateway</h1></body></html>" };
const refused = (status, detail) => Object.assign(new Error(`status ${status}`), { response: { status, data: detail === undefined ? BODY[status] : { detail } } });
// A file is asked for as a blob (lib/openProtectedFile), so the body of a refused open arrives as one.
const refusedOpen = (status, detail) => {
  const failure = refused(status, detail);
  const body = failure.response.data;
  failure.response.data = typeof body === "string" ? new Blob([body], { type: "text/plain" }) : new Blob([JSON.stringify(body)], { type: "application/json" });
  return failure;
};
const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });

beforeEach(() => { jest.clearAllMocks(); });

describe("where the switch is off, or nothing was handed over, nothing new shows", () => {
  test.each([
    ["a 404 (the switch is off)", () => Promise.reject(refused(404))],
    ["a server error", () => Promise.reject(refused(500))],
    ["a lost connection", () => Promise.reject(new Error("Network Error"))],
    ["an answer that is not a list", () => Promise.resolve({ data: {} })],
    ["no handoffs", () => Promise.resolve({ data: { items: [] } })],
    ["handoffs only for another horse", () => Promise.resolve({ data: { items: [handoff({ horse_id: "h2" })] } })],
  ])("%s shows nothing", async (_, answer) => {
    api.get.mockImplementation(answer);
    const { container } = render(<DocumentHandoffsReceived horseId="h1" />);
    await waitFor(() => expect(api.get).toHaveBeenCalledWith(READ, {}));
    await settle();
    expect(container).toBeEmptyDOMElement();
  });
});

test("a handoff says what it is for, who it is from and what is in it; Open reads the document through the handoff", async () => {
  api.get.mockResolvedValue({ data: { items: [handoff(), handoff({ id: "pdh2", horse_id: "h2", horse_name: "Dart" })] } });
  openProtectedFile.mockResolvedValue(undefined);
  render(<DocumentHandoffsReceived horseId="h1" testid="owner-document-handoffs" />);
  const section = await screen.findByTestId("owner-document-handoffs");
  expect(within(section).queryByTestId("owner-document-handoffs-pdh2")).toBeNull();
  const row = within(section).getByTestId("owner-document-handoffs-pdh1");
  expect(row).toHaveTextContent("Care instructions: Box rest for a week");
  expect(row).toHaveTextContent("From Dr Vale");
  expect(row).not.toHaveTextContent("Comet");   // the horse is the one on screen
  expect(row).toHaveTextContent("Lameness work-up · Vet report");
  fireEvent.click(within(row).getByTestId("owner-document-handoffs-open-pdh1-d1"));
  await waitFor(() => expect(openProtectedFile).toHaveBeenCalledWith(
    "/me/document-handoffs/pdh1/documents/d1/download", "workup.pdf", expect.objectContaining({ requestConfig: {} })));
  expect(toast.error).not.toHaveBeenCalled();
});

test("without a horse every handoff shows, each naming its horse", async () => {
  api.get.mockResolvedValue({ data: { items: [handoff(), handoff({ id: "pdh2", horse_id: "h2", horse_name: "Dart", purpose: "other", purpose_note: "Insurance form" })] } });
  render(<DocumentHandoffsReceived />);
  expect(await screen.findByTestId("document-handoffs-received-pdh1")).toHaveTextContent("From Dr Vale · Comet");
  expect(screen.getByTestId("document-handoffs-received-pdh2")).toHaveTextContent("Other: Insurance form");
  expect(screen.getByTestId("document-handoffs-received-pdh2")).toHaveTextContent("From Dr Vale · Dart");
});

test("a handoff whose documents can no longer be opened says so and offers nothing to open", async () => {
  api.get.mockResolvedValue({ data: { items: [handoff({ documents: [] })] } });
  render(<DocumentHandoffsReceived horseId="h1" />);
  expect(await screen.findByTestId("document-handoffs-received-none-pdh1")).toHaveTextContent("The documents in this handoff can no longer be opened.");
  expect(screen.queryByRole("button", { name: "Open" })).toBeNull();
});

test("a document that is no longer handed over says so, and the list is read again", async () => {
  api.get.mockResolvedValueOnce({ data: { items: [handoff()] } }).mockResolvedValueOnce({ data: { items: [] } });
  openProtectedFile.mockRejectedValueOnce(refusedOpen(404, "Document not found"));
  render(<DocumentHandoffsReceived horseId="h1" />);
  fireEvent.click(await screen.findByTestId("document-handoffs-received-open-pdh1-d1"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("This document is no longer available to open here."));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(screen.queryByTestId("document-handoffs-received")).toBeNull());   // withdrawn meanwhile
});

// The list is read again after an Open answered 401, 403 or 404 (DocumentHandoffsReceived.open.test.jsx has each answer).
test("a document that is no longer handed over, and a list that cannot be read again, leaves the handoffs shown, marked as possibly out of date", async () => {
  api.get.mockResolvedValueOnce({ data: { items: [handoff()] } }).mockRejectedValueOnce(refused(502));
  openProtectedFile.mockRejectedValueOnce(refusedOpen(404, "Document not found"));
  render(<DocumentHandoffsReceived horseId="h1" />);
  fireEvent.click(await screen.findByTestId("document-handoffs-received-open-pdh1-d1"));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  await settle();
  expect(screen.getByTestId("document-handoffs-received-pdh1")).toBeInTheDocument();
  expect(screen.getByTestId("document-handoffs-received-stale")).toHaveTextContent("This may be out of date: it could not be read again.");
});

test.each([[401], [403], [404]])("a read again refused with %s takes the handoffs away", async (status) => {
  api.get.mockResolvedValueOnce({ data: { items: [handoff()] } }).mockRejectedValueOnce(refused(status));
  openProtectedFile.mockRejectedValueOnce(refusedOpen(404, "Document not found"));
  render(<DocumentHandoffsReceived horseId="h1" />);
  fireEvent.click(await screen.findByTestId("document-handoffs-received-open-pdh1-d1"));
  await waitFor(() => expect(screen.queryByTestId("document-handoffs-received")).toBeNull());
});

test("a later read that answers takes the out-of-date mark away", async () => {
  api.get.mockResolvedValueOnce({ data: { items: [handoff()] } }).mockRejectedValueOnce(refused(502))
    .mockResolvedValueOnce({ data: { items: [handoff()] } });
  openProtectedFile.mockRejectedValueOnce(refusedOpen(404, "Document not found")).mockRejectedValueOnce(refusedOpen(404, "Document not found"));
  render(<DocumentHandoffsReceived horseId="h1" />);
  fireEvent.click(await screen.findByTestId("document-handoffs-received-open-pdh1-d1"));
  expect(await screen.findByTestId("document-handoffs-received-stale")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("document-handoffs-received-open-pdh1-d1"));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(3));
  await waitFor(() => expect(screen.queryByTestId("document-handoffs-received-stale")).toBeNull());
  expect(screen.getByTestId("document-handoffs-received-pdh1")).toBeInTheDocument();
});

// The context is the signed-in person, the barn and the person's role (hooks/useOperationalRecovery). An answer can
// arrive after the card's context is no longer current in two shapes:
// - After a change of person, barn or role, lib/api itself replaces whatever came back with an error that has no
//   response: each such change resets the session identity or the active barn, and lib/api checks every answer
//   against both.
// - After something lib/api does not check (a recovery seal on the same session, or the card leaving the page), the
//   server's answer arrives as sent.
describe("after the context on screen changes", () => {
  const EARLIER = "The request belongs to an earlier session or barn.";   // lib/api's own words
  const firstCapture = mockContext.capture;
  afterEach(() => { mockContext.capture = firstCapture; });

  test("opening a document carries the screen's context, so a file for an earlier person is not shown", async () => {
    const mine = () => true;
    mockContext.capture = () => mine;
    api.get.mockResolvedValue({ data: { items: [handoff()] } });
    openProtectedFile.mockResolvedValue(undefined);
    render(<DocumentHandoffsReceived horseId="h1" />);
    fireEvent.click(await screen.findByTestId("document-handoffs-received-open-pdh1-d1"));
    await waitFor(() => expect(openProtectedFile).toHaveBeenCalledTimes(1));
    expect(openProtectedFile.mock.calls[0][2].current).toBe(mine);
  });

  test.each([
    ["is refused by the server", () => refusedOpen(404, "Document not found")],
    ["is refused by lib/api as an earlier person's or barn's", () => new Error(EARLIER)],
  ])("a document whose read %s after the context changed says nothing and reads nothing again", async (_, failure) => {
    let live = true;
    mockContext.capture = () => () => live;
    api.get.mockResolvedValue({ data: { items: [handoff()] } });
    openProtectedFile.mockImplementationOnce(async () => { live = false; throw failure(); });
    render(<DocumentHandoffsReceived horseId="h1" />);
    fireEvent.click(await screen.findByTestId("document-handoffs-received-open-pdh1-d1"));
    await waitFor(() => expect(openProtectedFile).toHaveBeenCalledTimes(1));
    await settle();
    expect(toast.error).not.toHaveBeenCalled();
    expect(api.get).toHaveBeenCalledTimes(1);
  });

  // A 404's body is read before the card speaks, since the stored file reader's 404 carries a code and the handoff's
  // own does not. The context can change while it is read.
  test("a refused Open whose answer is still being read when the context changes says nothing and reads nothing again", async () => {
    let live = true;
    mockContext.capture = () => () => live;
    api.get.mockResolvedValue({ data: { items: [handoff()] } });
    openProtectedFile.mockRejectedValueOnce(refusedOpen(404, "Document not found"));
    const readAsText = FileReader.prototype.readAsText;
    let read;
    const wasRead = new Promise((resolve) => { read = resolve; });
    const reading = jest.spyOn(FileReader.prototype, "readAsText").mockImplementation(function start(body) {
      live = false;
      this.addEventListener("loadend", read);
      return readAsText.call(this, body);
    });
    try {
      render(<DocumentHandoffsReceived horseId="h1" />);
      fireEvent.click(await screen.findByTestId("document-handoffs-received-open-pdh1-d1"));
      await act(async () => { await wasRead; });
      await settle();
      expect(reading).toHaveBeenCalledTimes(1);
      expect(toast.error).not.toHaveBeenCalled();
      expect(api.get).toHaveBeenCalledTimes(1);
    } finally {
      reading.mockRestore();
    }
  });

  // The list is read again after an Open refused with 404. If the context changes while that read is out, its answer
  // is for another screen: it replaces nothing, marks nothing and takes nothing away.
  test.each([
    ["answers with another list", () => Promise.resolve({ data: { items: [] } })],
    ["fails", () => Promise.reject(refused(500))],
    ["is refused with 404", () => Promise.reject(refused(404))],
    ["is refused by lib/api as an earlier person's or barn's", () => Promise.reject(new Error(EARLIER))],
  ])("a list read again that %s after the context changed changes nothing", async (_, answer) => {
    let live = true;
    mockContext.capture = () => () => live;
    api.get.mockResolvedValueOnce({ data: { items: [handoff()] } })
      .mockImplementationOnce(async () => { live = false; return answer(); });
    openProtectedFile.mockRejectedValueOnce(refusedOpen(404, "Document not found"));
    render(<DocumentHandoffsReceived horseId="h1" />);
    fireEvent.click(await screen.findByTestId("document-handoffs-received-open-pdh1-d1"));
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
    await settle();
    expect(screen.getByTestId("document-handoffs-received-pdh1")).toBeInTheDocument();
    expect(screen.queryByTestId("document-handoffs-received-stale")).toBeNull();
  });
});

// The server lists a handoff only while it is active, the horse is still in the barn the handoff was made in, and this
// person is still its owner, its trainer or that barn's admin or manager; it lists a document only while it is not
// archived (core/provider_document_handoffs.py: _connected, _documents). The card says no more than that.
test("the card says what ends a handoff here, and that an archived document can no longer be opened", async () => {
  api.get.mockResolvedValue({ data: { items: [handoff()] } });
  render(<DocumentHandoffsReceived />);
  const card = await screen.findByTestId("document-handoffs-received");
  expect(card).toHaveTextContent("A handoff stays here only while the provider keeps it, the horse is still at the barn it was at when the handoff was made, and you are still the horse's owner, its trainer or an admin or manager of that barn.");
  expect(card).toHaveTextContent("A document the provider archives can no longer be opened.");
  expect(card).not.toHaveTextContent("you are connected to the horse");
});
