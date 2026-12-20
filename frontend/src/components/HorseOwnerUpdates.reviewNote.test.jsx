// FF-11-R005 (j): "Request changes" asks the reviewer for "an optional note for the author", and the server keeps it on
// the update it returns to draft (routes/owner_updates.py request_changes). The horse's updates list shows that note on
// the draft, where its author edits and resubmits it. Submitting, publishing and archiving keep the stored note
// (only a send-back rewrites it), so an update that is no longer a draft shows no old note.
import React from "react";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../lib/api";
import HorseOwnerUpdates from "./HorseOwnerUpdates";

jest.mock("../lib/api", () => ({ activeBarn: { get: () => "barn" }, api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() },
  fmtDate: () => "today" }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "author", barn_id: "barn", role: "barn_manager" } }) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true,
  default: () => ({ status: "ready", ready: true, preserve: jest.fn(), complete: jest.fn(), guardLeave: jest.fn() }) }));

const row = (id, status, extra = {}) => ({ id, horse_id: "horse-1", kind: "routine", visibility: "owner_facing", status,
  body: `Body of ${id}`, sensitive: false, created_at: "2026-12-01T10:00:00Z", updated_at: `v-${id}`, ...extra });

beforeEach(() => {
  api.get.mockReset().mockImplementation((url) => Promise.resolve({ data: url.startsWith("/recovery-drafts") ? { drafts: [] }
    : url.startsWith("/owner-updates?") ? [
      row("sent-back", "draft", { reviewed_by: "reviewer", review_note: "Name the farrier, and say when they come back." }),
      row("fresh", "draft", { review_note: null }),
      row("resubmitted", "pending_review", { reviewed_by: "reviewer", review_note: "A note already answered." }),
      row("published", "published", { reviewed_by: "reviewer", review_note: "An old note from a send-back." }),
      row("archived", "archived", { reviewed_by: "reviewer", review_note: "A note on an archived update." }),
    ] : [] }));
});

const open = () => render(<MemoryRouter><HorseOwnerUpdates horseId="horse-1" /></MemoryRouter>);

test("a draft sent back with a note shows the reviewer's note to whoever edits it", async () => {
  open();
  const draft = await screen.findByTestId("owner-update-row-sent-back");
  const note = within(draft).getByTestId("owner-update-review-note-sent-back");
  expect(note).toHaveTextContent("Changes Requested");
  expect(note).toHaveTextContent("Name the farrier, and say when they come back.");
});

test("a draft with no note shows no note box", async () => {
  open();
  await screen.findByTestId("owner-update-row-fresh");
  expect(screen.queryByTestId("owner-update-review-note-fresh")).toBeNull();
});

test.each([["resubmitted", "A note already answered."], ["published", "An old note from a send-back."],
  ["archived", "A note on an archived update."]])("an update that is %s shows no old reviewer's note", async (id, text) => {
  open();
  expect(await screen.findByTestId(`owner-update-row-${id}`)).toBeInTheDocument();
  expect(screen.queryByTestId(`owner-update-review-note-${id}`)).toBeNull();
  expect(screen.queryByText(text)).toBeNull();
});
