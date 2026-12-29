// FF-11-R005: a send-back that finished leaves only its completed private copy, and the account still lists that copy.
// The queue's "Unfinished Review Confirmation" card for it leaves once the journal finds only the completed copy, so a
// later visit has nothing left to confirm. A copy the journal finds unfinished, or with other copies to review, keeps
// its card. The owner updates list's "Unfinished Update Confirmation" card for a saved edit works the same way.
// The real queue, list, card editors and the listing of kept copies run here; only the journal and the API are stand-ins.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

let mockUser;
const mockSetters = [];
const mockOptions = [];
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), warning: jest.fn() } }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() },
  fmtDate: (s) => s, activeBarn: { get: () => "barn" } }));
jest.mock("../lib/ownerNeeded", () => ({ ...jest.requireActual("../lib/ownerNeeded"), withMergedHorses: (config) => config }));
jest.mock("../components/CitedSummary", () => ({ __esModule: true, default: () => null, useSummaryOffered: () => false }));
// The journal: it opens as "preparing", and each test says what opening the listed copy found.
jest.mock("../hooks/useProtectedDraft", () => {
  const { useState } = require("react");
  const useMockProtectedDraft = (options) => {
    mockOptions.push(options);
    const [state, setState] = useState({ status: "preparing", ready: false });
    mockSetters.push(setState);
    return { ...state, preserve: async () => true, complete: async () => true, guardLeave: (action) => action(), guardLocalLeave: (action) => action() };
  };
  return { __esModule: true, default: useMockProtectedDraft };
});

import { api } from "../lib/api";
import ReviewQueue from "./ReviewQueue";
import HorseOwnerUpdates from "../components/HorseOwnerUpdates";

// The update was sent back (now a draft at v2); the copy the account lists is the one kept for the send-back at v1.
const SENT_BACK = { id: "u1", horse_id: "h1", body: "Mercury finished the evening hand-walk.", kind: "routine", visibility: "owner_facing",
  status: "draft", sensitive: false, author_user_id: "tr", created_at: "2026-12-05", updated_at: "v2" };
const listed = (adapter) => ({ drafts: [{ draft_id: `${adapter}-d1`, subject_id: "h1", record_id: "u1", source_version: "v1" }], has_more: false });
const FINISHED = { status: "ready", ready: true, completionReviewed: true, retainedCopies: false };

beforeEach(() => {
  mockUser = { id: "synthetic-manager", role: "barn_manager", barn_id: "barn" };
  mockSetters.length = 0; mockOptions.length = 0;
  api.get.mockReset().mockImplementation((url) => {
    if (url.startsWith("/recovery-drafts?adapter=")) return Promise.resolve({ data: listed(url.split("adapter=")[1]) });
    if (url === "/owner-updates/u1") return Promise.resolve({ data: SENT_BACK });
    return Promise.resolve({ data: [] });
  });
  api.post.mockReset().mockResolvedValue({ data: {} });
});
const journalFinds = (state) => act(() => { mockSetters.forEach((set) => set((old) => ({ ...old, ...state }))); });
const cardOptions = (adapter) => mockOptions.filter((options) => options.adapter === adapter && options.sourceVersion === "v1");
const queueLoads = () => api.get.mock.calls.filter(([url]) => url === "/owner-updates?status=pending_review").length;
const queue = () => render(<MemoryRouter><ReviewQueue /></MemoryRouter>);

test("a finished send-back's card leaves once the journal finds only its completed copy", async () => {
  queue();
  expect(await screen.findByText("Unfinished Review Confirmation")).toBeInTheDocument();
  // The card's editor asks the journal whether the copy it opened was already finished.
  expect(cardOptions("owner_update_review").at(-1)).toEqual(expect.objectContaining({ reviewCompletion: true, recordId: "u1" }));
  const loadsBefore = queueLoads();
  journalFinds(FINISHED);
  await waitFor(() => expect(screen.queryByText("Unfinished Review Confirmation")).not.toBeInTheDocument());
  expect(screen.queryByTestId("review-request-changes-u1")).not.toBeInTheDocument();
  await waitFor(() => expect(queueLoads()).toBeGreaterThan(loadsBefore));   // the queue is read again, as after a send-back here
  expect(api.post).not.toHaveBeenCalled();   // nothing is sent
});

test("a copy the journal opens without a recorded send-back keeps its card", async () => {
  queue();
  expect(await screen.findByText("Unfinished Review Confirmation")).toBeInTheDocument();
  journalFinds({ status: "ready", ready: true, completionReviewed: false, retainedCopies: false });
  await act(async () => { await new Promise((done) => setTimeout(done, 50)); });
  expect(screen.getByText("Unfinished Review Confirmation")).toBeInTheDocument();
  expect(screen.getByTestId("review-request-changes-u1")).toBeInTheDocument();
});

test("a finished send-back with other kept copies still to review keeps its card", async () => {
  queue();
  expect(await screen.findByText("Unfinished Review Confirmation")).toBeInTheDocument();
  journalFinds({ ...FINISHED, retainedCopies: true });
  await act(async () => { await new Promise((done) => setTimeout(done, 50)); });
  expect(screen.getByText("Unfinished Review Confirmation")).toBeInTheDocument();
});

test("a live row's Request Changes editor does not ask about finished copies", async () => {
  api.get.mockImplementation((url) => {
    if (url.startsWith("/recovery-drafts?adapter=")) return Promise.resolve({ data: { drafts: [], has_more: false } });
    if (url === "/owner-updates?status=pending_review") return Promise.resolve({ data: [{ ...SENT_BACK, status: "pending_review" }] });
    return Promise.resolve({ data: [] });
  });
  queue();
  expect(await screen.findByTestId("review-request-changes-u1")).toBeInTheDocument();
  expect(mockOptions.filter((options) => options.adapter === "owner_update_review").at(-1).reviewCompletion).toBe(false);
});

test("a saved edit's card on the owner updates list leaves once the journal finds only its completed copy", async () => {
  render(<MemoryRouter><HorseOwnerUpdates horseId="h1" /></MemoryRouter>);
  expect(await screen.findByText("Unfinished Update Confirmation")).toBeInTheDocument();
  expect(cardOptions("owner_update_edit").at(-1)).toEqual(expect.objectContaining({ reviewCompletion: true, recordId: "u1" }));
  journalFinds(FINISHED);
  await waitFor(() => expect(screen.queryByText("Unfinished Update Confirmation")).not.toBeInTheDocument());
  expect(api.patch).not.toHaveBeenCalled();
});

test("a saved edit's card with words changed in it stays", async () => {
  render(<MemoryRouter><HorseOwnerUpdates horseId="h1" /></MemoryRouter>);
  expect(await screen.findByText("Unfinished Update Confirmation")).toBeInTheDocument();
  fireEvent.change(screen.getByTestId("edit-body-u1"), { target: { value: "Mercury finished the walk and ate well." } });
  journalFinds(FINISHED);
  await act(async () => { await new Promise((done) => setTimeout(done, 50)); });
  expect(screen.getByText("Unfinished Update Confirmation")).toBeInTheDocument();
  expect(screen.getByTestId("edit-body-u1")).toHaveValue("Mercury finished the walk and ate well.");
});
