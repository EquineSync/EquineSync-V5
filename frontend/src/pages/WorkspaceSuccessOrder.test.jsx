// Arena Schedule and Equipment, with the real workspace editor: once a held action is confirmed completed, the version
// is read before the rows and nothing after them, so the next action is checked against the rows shown. The receipt
// check is the path to test: a direct action reloads the page again after it returns, which hid the old order.
import React from "react";
import { fireEvent, render, screen, waitFor, act } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), warning: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "m1", role: "barn_manager", barn_id: "barn" } }) }));
let mockDraft = null;
const mockDraftResult = { status: "account", ready: true, preserve: async () => true, complete: async () => true };  // stable
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: (o) => { if (o.adapter === "workspace_module") mockDraft = o; return mockDraftResult; } }));
const mockRecovery = { busy: false, capture: () => () => true, requestConfig: {}, refreshSource: async () => {} };  // Arena's sharing note
jest.mock("../hooks/useOperationalRecovery", () => ({ ...jest.requireActual("../hooks/useOperationalRecovery"), __esModule: true, default: () => mockRecovery }));
jest.mock("../components/onboarding/OperationalRecoveryStatus", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/ArenaResourcesCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/QuickAddSheet", () => ({ __esModule: true, default: () => null }));
import { api } from "../lib/api";
import ArenaSchedule from "./ArenaSchedule";
import Equipment from "./Equipment";

const PAGES = [
  ["Arena Schedule", ArenaSchedule, "/feature-modules/arena-schedule",
    { id: "b1", data: { arena_name: "Indoor", title: "Lesson block", date: "2099-01-02", status: "open" } }],
  ["Equipment", Equipment, "/feature-modules/equipment", { id: "e1", data: { name: "Saddle", category: "tack", condition: "good" } }],
];

beforeEach(() => { jest.clearAllMocks(); mockDraft = null; });

test.each(PAGES)("%s: a confirmed held action reads the version, then the rows, and the next action uses that version",
  async (_name, Page, rowsUrl, row) => {
    let n = 0; const reads = [];
    api.get.mockImplementation(async (url) => {
      if (url === "/editor-sources/workspace_module") { const v = `v${++n}`; reads.push(v); return { data: { source_version: v } }; }
      if (url === rowsUrl) { reads.push("rows"); return { data: { records: [row] } }; }
      if (url === "/editor-commands/workspace_module/archive/held-1") {
        return { data: { state: "completed", request_id: "held-1", adapter: "workspace_module", action: "archive", result: { id: row.id } } };
      }
      if (url === "/arena-schedule-share") return { data: { share: {}, blocks: [] } };
      if (url === "/equipment-ownership/unresolved") return { data: [] };
      return { data: {} };
    });
    api.post.mockImplementation(async (url, body) => ({ data: { state: "completed", request_id: body.request_id,
      adapter: "workspace_module", action: url.split("/").pop(), result: { id: row.id } } }));
    render(<MemoryRouter><Page /></MemoryRouter>);
    await waitFor(() => expect(screen.getByRole("button", { name: "Archive" })).toBeEnabled());
    // An archive held from before, restored with its draft: the page waits for its receipt.
    act(() => mockDraft.onRestore({ form: { target_id: row.id, data: {} }, baseVersion: `v${n}`, pendingCreate: { request_id: "held-1", action: "archive", state: "unknown" } }));
    const check = await screen.findByRole("button", { name: "Check saved action" });
    reads.length = 0;
    fireEvent.click(check);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Check saved action" })).not.toBeInTheDocument());
    await waitFor(() => expect(reads).toContain("rows"));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(reads.at(-1)).toBe("rows");  // no version read after the rows
    const shown = reads.at(-2);  // the version read just before the rows shown
    expect(shown).toMatch(/^v\d+$/);
    await waitFor(() => expect(screen.getByRole("button", { name: "Archive" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Archive" }));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    expect(api.post.mock.calls[0][1].base_version).toBe(shown);
  });
