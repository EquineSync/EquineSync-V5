// G-017 (k), FF-11-R005: a reviewer's finished send-back leaves no "Unfinished review confirmation" card.
// Sending an update back saves a completion marker on its private recovery draft. The server keeps that draft for a
// late branch from another device, and discovery now marks it `completed: true`. The queue then leaves the draft out,
// unless this device's own journal still holds an unsent branch of it, which still needs its card to be recovered.
// The real useOwnerUpdateRecoveryContexts runs here; the journal is a stand-in (jsdom has no IndexedDB).
import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

let mockLocal = [];
let mockJournalFails = false;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "reviewer", role: "barn_manager", barn_id: "barn" } }) }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s,
  activeBarn: { get: () => "barn" } }));
jest.mock("../lib/protectedDraftJournal", () => ({ ...jest.requireActual("../lib/protectedDraftJournal"),
  createDraftJournal: () => ({ list: async (draftId) => {
    if (mockJournalFails) throw new Error("Private recovery storage is unavailable.");
    return mockLocal.filter((record) => record.draft_id === draftId);
  } }) }));
jest.mock("../components/OwnerUpdateEditors", () => ({ OwnerUpdateEditor: () => null,
  ReviewNoteEditor: ({ update }) => <button data-testid={`review-request-changes-${update.id}`}>Request changes</button> }));
jest.mock("../lib/recoveryLifecycle", () => ({ ...jest.requireActual("../lib/recoveryLifecycle"), registerRecoveryLifecycle: () => () => {} }));
jest.mock("../lib/ownerNeeded", () => ({ ...jest.requireActual("../lib/ownerNeeded"), withMergedHorses: (config) => config }));

import { api } from "../lib/api";
import ReviewQueue from "./ReviewQueue";

const CARD = "Unfinished review confirmation";
// The update the reviewer sent back: a draft again, at a newer version than the one the review draft is bound to.
const SENT_BACK = { id: "u1", horse_id: "h1", body: "Mercury finished the evening hand-walk.", kind: "routine", status: "draft",
  visibility: "owner_facing", sensitive: false, author_user_id: "tr", created_at: "2026-12-05", updated_at: "v4" };
let descriptor;
const unsent = (extra = {}) => ({ id: "branch-1", draft_id: "d1", revision: 1, write_id: "w1", completed: false, acknowledged: false,
  conflict_archive: false, ...extra });

beforeEach(() => {
  mockLocal = [];
  mockJournalFails = false;
  descriptor = { draft_id: "d1", subject_id: "h1", record_id: "u1", source_version: "v3", completed: true };
  api.get.mockReset().mockImplementation((url) => {
    if (url.startsWith("/recovery-drafts")) return Promise.resolve({ data: { drafts: [descriptor], has_more: false } });
    if (url === "/owner-updates/u1") return Promise.resolve({ data: SENT_BACK });
    if (url.startsWith("/owner-updates?")) return Promise.resolve({ data: [] });
    return Promise.resolve({ data: [] });
  });
});

// The queue has read the update the draft names, and anything that answer leads to has rendered.
const settled = async () => {
  render(<MemoryRouter><ReviewQueue /></MemoryRouter>);
  await waitFor(() => expect(api.get.mock.calls.some(([url]) => url === "/owner-updates/u1")).toBe(true));
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
};

test("a finished send-back leaves no Unfinished review confirmation", async () => {
  await settled();
  expect(screen.queryByText(CARD)).toBeNull();
  expect(screen.queryByTestId("review-request-changes-u1")).toBeNull();
});

test("a branch this device already sent, or saw finished, does not hold the card", async () => {
  mockLocal = [unsent({ id: "sent", acknowledged: true }), unsent({ id: "done", completed: true, record_id: "branch-0" })];
  await settled();
  expect(screen.queryByText(CARD)).toBeNull();
});

test("a finished send-back keeps its card on a device whose journal still holds an unsent branch of that draft", async () => {
  mockLocal = [unsent()];
  await settled();
  expect(screen.getByText(CARD)).toBeInTheDocument();
  expect(screen.getByTestId("review-request-changes-u1")).toBeInTheDocument();
});

test("another draft's unsent branch on this device does not hold this one's card", async () => {
  mockLocal = [unsent({ draft_id: "d-other" })];
  await settled();
  expect(screen.queryByText(CARD)).toBeNull();
});

test("when this device's journal cannot be read, the card stays", async () => {
  mockJournalFails = true;
  await settled();
  expect(screen.getByText(CARD)).toBeInTheDocument();
});

test("a draft discovery doesn't call finished keeps its card, as before", async () => {
  delete descriptor.completed;
  await settled();
  expect(screen.getByText(CARD)).toBeInTheDocument();
});
