// G-042, FF-11-R005: an author's finished edit of a draft leaves no "Unfinished update confirmation", and the draft's
// row keeps its editor and its Submit for review and Publish buttons. Saving the edit saves a completion marker on its
// private recovery draft; the server keeps the draft for a late branch from another device, and discovery now marks
// it `completed: true`. The list leaves it out unless this device's own journal still holds an unsent branch of it.
// The real useOwnerUpdateRecoveryContexts runs here; the journal is a stand-in (jsdom has no IndexedDB).
import React from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../lib/api";
import HorseOwnerUpdates from "./HorseOwnerUpdates";

let mockLocal = [];
jest.mock("../lib/api", () => ({ activeBarn: { get: () => "barn" }, api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() },
  fmtDate: () => "today" }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "author", barn_id: "barn", role: "barn_manager" } }) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true,
  default: () => ({ status: "ready", ready: true, preserve: jest.fn(), complete: jest.fn(), guardLeave: jest.fn() }) }));
jest.mock("../lib/protectedDraftJournal", () => ({ ...jest.requireActual("../lib/protectedDraftJournal"),
  createDraftJournal: () => ({ list: async (draftId) => mockLocal.filter((record) => record.draft_id === draftId) }) }));

const CARD = "Unfinished update confirmation";
// The draft as it stands after the edit: a newer version than the one the edit's recovery draft is bound to.
const EDITED = { id: "u2", horse_id: "horse-1", kind: "routine", visibility: "owner_facing", status: "draft", sensitive: false,
  may_publish: true, body: "Evening hand-walk done, 20 minutes.", created_at: "2026-12-01T10:00:00Z", updated_at: "v5" };
const unsent = (extra = {}) => ({ id: "branch-1", draft_id: "d2", revision: 1, write_id: "w1", completed: false, acknowledged: false,
  conflict_archive: false, ...extra });

beforeEach(() => {
  mockLocal = [];
  api.get.mockReset().mockImplementation((url) => Promise.resolve({ data:
    url.startsWith("/recovery-drafts") ? { drafts: [{ draft_id: "d2", subject_id: "horse-1", record_id: "u2", source_version: "v4",
      completed: true }], has_more: false }
    : url === "/owner-updates/u2" ? EDITED
    : url.startsWith("/owner-updates?") ? [EDITED] : [] }));
});

const settled = async () => {
  render(<MemoryRouter><HorseOwnerUpdates horseId="horse-1" /></MemoryRouter>);
  await screen.findByTestId("owner-update-row-u2");
  await waitFor(() => expect(api.get.mock.calls.some(([url]) => url === "/owner-updates/u2")).toBe(true));
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
};

test("a finished draft edit leaves no Unfinished update confirmation, and the row keeps its editor and buttons", async () => {
  await settled();
  expect(screen.queryByText(CARD)).toBeNull();
  const row = screen.getByTestId("owner-update-row-u2");
  expect(within(row).getByTestId("update-edit-u2")).toBeInTheDocument();
  expect(within(row).getByTestId("update-submit-u2")).toBeInTheDocument();
  expect(within(row).getByTestId("update-publish-u2")).toBeInTheDocument();
});

test("a finished draft edit keeps its card on a device whose journal still holds an unsent branch of that draft", async () => {
  mockLocal = [unsent()];
  await settled();
  expect(screen.getByText(CARD)).toBeInTheDocument();
  // The row's own controls wait while the card is open, as before.
  expect(within(screen.getByTestId("owner-update-row-u2")).queryByTestId("update-submit-u2")).toBeNull();
});
