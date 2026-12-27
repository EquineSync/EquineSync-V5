// Account deletion, barn side: what the care ledger tab shows of care requests and care messages whose sender deleted
// their account. Rows as the server returns them afterward: backend/core/care_owner_requests.py (_forget, _project) and
// core/service_request_deletion.py; tests/test_account_deletion_care_requests.py and _barn_requests.py.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
const mockActor = { id: "mgr-1", barn_id: "barn", role: "barn_manager" };
let mockEditor;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => mockActor.barn_id } }));
jest.mock("../lib/writeQueue", () => ({ enqueue: jest.fn(), prepareDailyCheckKey: jest.fn(), subscribe: () => () => {} }));
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: () => {
  if (!mockEditor) {
    mockEditor = { disabled: false, locked: false, pending: null, busy: false, recovery: { status: "inactive" }, requestConfig: {},
      capture: () => () => true, guardLeave: (action) => action(), execute: jest.fn(), read: (...a) => require("../lib/api").api.get(...a) };
  }
  return mockEditor;
} }));
import { api } from "../lib/api";
import CareLedgerTab from "./CareLedgerTab";

const REMOVED = "The message was removed when its sender's account was deleted.";
const SENDER_GONE = "The account that sent this request was deleted. Anything they wrote on it was removed.";
const ASKED = "2026-11-01T10:00:00+00:00", CLOSED = "2026-11-20T10:00:00+00:00";
const request = (over = {}) => ({ id: "cor_1", horse_id: "h1", category: "care_change", details: "Half ration while on box rest", duration: "ongoing",
  temporary: null, service: null, visibility: null, price: null, attachments: [], status: "submitted", requested_by: { user_id: "owner-1", name: "Olive Owner" },
  created_at: ASKED, closed: null, status_history: [{ status: "submitted", at: ASKED, by: "owner-1" }], temporary_state: null, ...over });
const gone = { details: null, requested_by: { user_id: "owner-2", name: "Deleted User" }, sender_deleted: true };
const withdrawn = { ...gone, status: "withdrawn", closed: { status: "withdrawn", at: CLOSED, by: { user_id: null, name: null }, reason: null } };
const ended = (over = {}) => request({ duration: "temporary", temporary: { start_date: "2026-11-10", end_date: "2026-11-24", timezone: "America/New_York", afterward: "review" },
  temporary_state: { phase: "ended", today: "2026-11-25", afterward: "review", review_required: true, end_review: null, note: "The requested dates have passed." }, ...over });
const message = (over = {}) => ({ id: "srq_1", request_type: "care_follow_up", preferred_contact: "phone", message: "Any update on her coat?", status: "new", ...over });

const show = ({ requests = [], messages = [] }) => {
  api.get.mockImplementation(async (url) => {
    if (url === "/horse-ledger/h1") return { data: { horse: { id: "h1", name: "Comet" }, view: "staff", profile: {}, daily_checks: [], alerts: [], history: [] } };
    if (url === "/horse-ledger/h1/owner-service-requests") return { data: { items: messages } };
    if (url === "/horses/h1/care-requests") return { data: { items: requests } };
    if (url.startsWith("/horse-ledger/")) return { data: { items: [] } };
    throw Object.assign(new Error("404"), { response: { status: 404, data: { detail: "Not Found" } } });
  });
  return render(<MemoryRouter><CareLedgerTab horseId="h1" /></MemoryRouter>);
};
const row = (id) => screen.findByTestId(`barn-care-request-${id}`);
const WRITE_TO_THEM = { name: "Message the Person Who Asked" };

beforeEach(() => { jest.clearAllMocks(); });

test("a withdrawn request says the sender's account was deleted, keeps its kind, and offers nothing that would reach them", async () => {
  show({ requests: [request(), request({ id: "cor_2", ...withdrawn })] });
  const cleared = await row("cor_2"), kept = await row("cor_1");
  expect(within(cleared).getByTestId("care-request-sender-deleted-cor_2")).toHaveTextContent(SENDER_GONE);
  expect(within(cleared).getByText(/by Deleted User/)).toBeInTheDocument();
  expect(within(cleared).getByText("Ongoing")).toBeInTheDocument();
  // Closed by nobody: the date, and no name in place of one.
  expect(within(cleared).getByText(/^Withdrawn /).textContent).not.toMatch(/ by /);
  expect(within(cleared).queryByRole("button", WRITE_TO_THEM)).not.toBeInTheDocument();
  expect(within(cleared).queryByRole("button", { name: "Cancel Request" })).not.toBeInTheDocument();
  expect(within(cleared).getByRole("button", { name: "Messages About This Request" })).toBeInTheDocument();
  expect(within(kept).queryByTestId("care-request-sender-deleted-cor_1")).not.toBeInTheDocument();
  expect(within(kept).getByRole("button", WRITE_TO_THEM)).toBeInTheDocument();
});

test("a person who withdrew their own request before they left is named as deleted there too", async () => {
  show({ requests: [request({ ...withdrawn, closed: { ...withdrawn.closed, by: { user_id: "owner-2", name: "Deleted User" } } })] });
  expect(within(await row("cor_1")).getByText(/^Withdrawn .* by Deleted User\.$/)).toBeInTheDocument();
});

test("a service they described and a visibility change show what is left, with no empty lines", async () => {
  show({ requests: [
    request({ id: "cor_own", ...withdrawn, category: "service", duration: null, service: { kind: "custom", description: null }, price: { state: "not_quoted", note: "Not quoted." } }),
    request({ id: "cor_list", ...withdrawn, category: "service", duration: null, service: { kind: "catalog", description: "Body clip" }, price: null }),
    request({ id: "cor_see", ...withdrawn, category: "visibility", duration: null, visibility: { what: null, with_whom: null } }),
    request({ id: "cor_kept", category: "visibility", duration: null, visibility: { what: "Vet notes", with_whom: "My trainer" } })] });
  expect(within(await row("cor_own")).getByText("Service: one the person who asked described themselves")).toBeInTheDocument();
  expect(within(await row("cor_list")).getByText("Service: Body clip")).toBeInTheDocument();
  const see = await row("cor_see"), kept = await row("cor_kept");
  expect(within(see).queryByText(/^What:/)).not.toBeInTheDocument();
  expect(within(see).queryByText(/^With whom:/)).not.toBeInTheDocument();
  expect(within(kept).getByText("What: Vet notes")).toBeInTheDocument();
  expect(within(kept).getByText("With whom: My trainer")).toBeInTheDocument();
});

test("an ended change still asks for its review, and never says the person who asked will see the note", async () => {
  show({ requests: [ended(gone), ended({ id: "cor_2" })] });
  const cleared = await row("cor_1"), kept = await row("cor_2");
  expect(within(cleared).getByTestId("care-request-review-required-cor_1")).toHaveTextContent("Review required");
  expect(within(cleared).getByTestId("care-request-dates-cor_1")).toBeInTheDocument();
  for (const [item, words, refusal] of [[cleared, "Note", "A note is required."],
    [kept, "Note (the person who asked sees it)", "A note is required. The person who asked sees it."]]) {
    fireEvent.click(within(item).getByRole("button", { name: "Record the End Review" }));
    expect(within(item).getByRole("textbox", { name: words })).toBeInTheDocument();
    fireEvent.click(within(item).getByRole("radio", { name: "No change is needed" }));
    fireEvent.click(within(item).getByRole("button", { name: "Record the Review" }));
    expect(within(item).getByRole("alert").textContent).toBe(refusal);
  }
  fireEvent.change(within(cleared).getByRole("textbox", { name: "Note" }), { target: { value: "Back on the usual ration." } });
  api.post.mockResolvedValueOnce({ data: { replayed: false, request: ended({ ...gone, temporary_state: { ...ended().temporary_state, review_required: false,
    end_review: { outcome: "no_change", note: "Back on the usual ration.", at: CLOSED, by: { user_id: "mgr-1", name: "Mia Manager" } } } }) } });
  fireEvent.click(within(cleared).getByRole("button", { name: "Record the Review" }));
  expect(await screen.findByTestId("care-request-end-review-cor_1")).toHaveTextContent("Back on the usual ration.");
});

test("cancelling one that is still open asks for a reason without saying the person who asked sees it", async () => {
  show({ requests: [ended(gone), ended({ id: "cor_2" })] });
  for (const [id, words] of [["cor_1", "Reason"], ["cor_2", "Reason (the person who asked sees it)"]]) {
    const item = await row(id);
    fireEvent.click(within(item).getByRole("button", { name: "Cancel Request" }));
    expect(within(item).getByRole("textbox", { name: words })).toBeInTheDocument();
  }
});

test("a care message says it was removed, or keeps its service type line, and its status can still be set", async () => {
  show({ messages: [message(), message({ id: "srq_2", message: "", preferred_contact: "app", status: "resolved", sender_deleted_at: CLOSED }),
    message({ id: "srq_3", message: "Service type: grooming", preferred_contact: "app", status: "resolved", sender_deleted_at: CLOSED })] });
  expect(await screen.findByTestId("staff-owner-request-row-srq_2")).toHaveTextContent(REMOVED);
  expect(screen.getByTestId("staff-owner-request-status-mutator-srq_2")).toHaveValue("resolved");
  expect(screen.getByTestId("staff-owner-request-status-mutator-srq_2")).toBeEnabled();
  expect(screen.getByTestId("staff-owner-request-row-srq_3")).toHaveTextContent("Service type: grooming");
  expect(screen.getByTestId("staff-owner-request-row-srq_1")).toHaveTextContent("Any update on her coat?");
  await waitFor(() => expect(screen.getAllByText(REMOVED)).toHaveLength(1));
  // The sentence wraps, so it is read whole; a message someone wrote stays on one line.
  expect(screen.getByText(REMOVED)).not.toHaveClass("truncate");
  expect(screen.getByText("Any update on her coat?")).toHaveClass("truncate");
});
