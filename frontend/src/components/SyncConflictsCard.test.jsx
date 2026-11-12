// WS-D4: held writes are shown for review; only barn management (admin, barn owner, barn manager) can decide.
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDateTime: (s) => s }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));

import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import SyncConflictsCard from "./SyncConflictsCard";

const held = { id: "sc_1", kind: "medication_log", item_label: "Bute", differences: ["notes"], queued_at: "2026-09-22T07:00:00Z", incoming_written_id: null };

test("a barn manager sees the held note and can keep the existing record", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  api.get.mockResolvedValueOnce({ data: { items: [held], count: 1 } }).mockResolvedValueOnce({ data: { items: [], count: 0 } });
  api.post.mockResolvedValueOnce({ data: { status: "resolved" } });
  render(<SyncConflictsCard />);
  expect(await screen.findByTestId("sync-conflict-sc_1")).toHaveTextContent("Medication note");
  expect(screen.getByTestId("sync-conflict-sc_1")).toHaveTextContent("Differs in: notes");
  fireEvent.click(screen.getByTestId("sync-conflict-keep-sc_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/sync-conflicts/sc_1/resolve", { decision: "keep_existing" }));
  await waitFor(() => expect(screen.queryByTestId("sync-conflicts-card")).toBeNull());
});

test("a barn owner is barn management and can decide too", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_owner" } });
  api.get.mockResolvedValueOnce({ data: { items: [held], count: 1 } });
  render(<SyncConflictsCard />);
  expect(await screen.findByTestId("sync-conflict-keep-sc_1")).toBeInTheDocument();
});

test("a groom sees the held note but no decision buttons", async () => {
  useAuth.mockReturnValue({ user: { role: "groom" } });
  api.get.mockResolvedValueOnce({ data: { items: [held], count: 1 } });
  render(<SyncConflictsCard horseId="h1" />);
  expect(await screen.findByTestId("sync-conflict-readonly-sc_1")).toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflict-keep-sc_1")).toBeNull();
  expect(api.get).toHaveBeenCalledWith("/sync-conflicts", { params: { status: "open", horse_id: "h1" } });
});

test("nothing renders when nothing is held", async () => {
  useAuth.mockReturnValue({ user: { role: "admin" } });
  api.get.mockResolvedValueOnce({ data: { items: [], count: 0 } });
  const { container } = render(<SyncConflictsCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container.querySelector('[data-testid="sync-conflicts-card"]')).toBeNull();
});
