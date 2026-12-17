// FF-10-R007 slice 3: the barn's documents waiting for review; nothing where the read is refused or the lane is off.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, fmtDate: (s) => String(s).slice(0, 10) }));
import { api } from "../lib/api";
import DocumentReviewQueue from "./DocumentReviewQueue";

const row = { id: "d1", horse_id: "h 1", horse_name: "Comet", title: "Coggins 2026", kind_label: "Coggins / EIA", issued_at: "2026-10-01",
  expires_at: "2027-10-01", uploaded_by_name: "Ada", uploaded_at: "2026-11-01T09:00:00Z" };
const view = () => render(<MemoryRouter><DocumentReviewQueue /></MemoryRouter>);

test.each([404, 403])("a %s shows nothing", async (status) => {
  api.get.mockRejectedValue({ response: { status } });
  const { container } = view();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/documents/review-queue"));
  await new Promise((r) => setTimeout(r, 0));
  expect(container).toBeEmptyDOMElement();
});

test("an empty queue shows nothing", async () => {
  api.get.mockResolvedValue({ data: { items: [], count: 0, truncated: false } });
  const { container } = view();
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  await new Promise((r) => setTimeout(r, 0));
  expect(container).toBeEmptyDOMElement();
});

test("each document shows its dates and links to its horse's documents", async () => {
  api.get.mockResolvedValue({ data: { count: 2, truncated: false, items: [row,
    { ...row, id: "d2", issued_at: null, expires_at: null, expiry: "unknown", title: "", horse_name: "" }] } });
  view();
  const first = await screen.findByTestId("document-review-d1");
  expect(first).toHaveTextContent("Coggins 2026 · Comet");
  expect(first).toHaveTextContent("Issued 2026-10-01 · expires 2027-10-01");
  expect(first).toHaveTextContent("Added by Ada on 2026-11-01");
  expect(screen.getByTestId("document-review-open-d1")).toHaveAttribute("href", "/horses/h%201?tab=care#staff-horse-documents");
  expect(screen.getByRole("link", { name: "Review Coggins 2026 for Comet" })).toBeInTheDocument();
  expect(screen.getByTestId("document-review-d2")).toHaveTextContent("Issue date not given · expiry unknown");
  expect(screen.queryByTestId("document-review-more")).not.toBeInTheDocument();
});

test("a long queue says only the oldest are shown, with the full count", async () => {
  api.get.mockResolvedValue({ data: { items: [row], count: 250, truncated: true } });
  view();
  expect(await screen.findByTestId("document-review-queue")).toHaveTextContent("Documents to review (250)");
  expect(screen.getByTestId("document-review-more")).toHaveTextContent("The oldest 1 are shown.");
});

// FF-01-R006 (R006-1b), the lead (23 Nov 2026): a 5xx says "could not be loaded" with Try again (a 403 or 404 still
// shows nothing, above); each read says when it was made on the barn's clock (Kiritimati, GMT+14 or "Kiritimati Time": no test machine's).
const BARN_ZONE = "Pacific/Kiritimati";
// The viewer's own zone, as lib/barnTime names it (shortGeneric, else short): what the fallback must show.
const viewerZone = () => { for (const name of ["shortGeneric", "short"]) { try { return new Intl.DateTimeFormat([], { timeZoneName: name }).formatToParts(new Date()).find((part) => part.type === "timeZoneName").value; } catch { /* the next name */ } } return ""; };
const inBarn = () => render(<MemoryRouter><DocumentReviewQueue timezone={BARN_ZONE} /></MemoryRouter>);

test("a failed read says so with Try again and when it was tried, in barn time", async () => {
  api.get.mockReset();
  api.get.mockRejectedValueOnce({ response: { status: 500 } })
    .mockResolvedValueOnce({ data: { items: [row], count: 1, truncated: false } });
  inBarn();
  expect(await screen.findByTestId("document-review-queue-read-failed"))
    .toHaveTextContent("Documents to review could not be loaded. Check your connection before assuming there are none.");
  expect(screen.getByTestId("document-review-queue-checked")).toHaveTextContent(/Checked .*(GMT\+14|Kiritimati)/);
  screen.getByRole("button", { name: "Try again" }).click();
  expect(await screen.findByTestId("document-review-d1")).toBeInTheDocument();
  expect(screen.getByTestId("document-review-queue-checked")).toHaveTextContent(/Checked .*(GMT\+14|Kiritimati)/);
});

test.each([[{ items: "x", count: 1 }], [{ items: [row] }], [[]], [{ items: [null], count: 1 }], [{ items: [{ title: "No id" }], count: 1 }]])("an answer in the wrong shape %p is a failed read", async (data) => {
  api.get.mockReset();
  api.get.mockResolvedValueOnce({ data });
  view();
  expect(await screen.findByTestId("document-review-queue-read-failed")).toBeInTheDocument();
});

test("without the barn's zone, the time is the viewer's own clock, with its zone named", async () => {
  api.get.mockReset();
  api.get.mockResolvedValueOnce({ data: { items: [row], count: 1, truncated: false } });
  view();
  await screen.findByTestId("document-review-d1");
  expect(screen.getByTestId("document-review-queue-checked")).toHaveTextContent(/Checked \d{1,2}[:.]\d{2}(\s?[AaPp]\.?\s?[Mm]\.?)?\s\S+/);
  expect(screen.getByTestId("document-review-queue-checked")).toHaveTextContent(viewerZone());
});

// CodeRabbit (#1699), second pass: every field the card shows is in its own shape, else the read failed.
test.each([[{ title: {} }], [{ horse_id: 7 }], [{ uploaded_at: [] }]])(
  "a document whose shown field is in the wrong shape (%p) is a failed read", async (bad) => {
    api.get.mockReset();
    api.get.mockResolvedValueOnce({ data: { items: [{ ...row, ...bad }], count: 1, truncated: false } });
    view();
    expect(await screen.findByTestId("document-review-queue-read-failed")).toBeInTheDocument();
  });

// The lead (24 Nov 2026, 00:02Z): a 401 means the sign-in has ended. The rows are cleared, with no stale note, and one
// line says to sign in again.
test("a 401 says to sign in again, never 'could not be loaded'", async () => {
  api.get.mockReset();
  api.get.mockRejectedValueOnce({ response: { status: 401 } });
  inBarn();
  expect(await screen.findByTestId("document-review-queue-read-signed-out")).toHaveTextContent("Sign in again to see this.");
  expect(screen.queryByTestId("document-review-queue-read-failed")).not.toBeInTheDocument();
});
