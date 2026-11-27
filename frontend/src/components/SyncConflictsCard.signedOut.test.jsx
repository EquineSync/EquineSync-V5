// FF-01-R006 (R006-1b): a 401 on a refresh clears every row the reader still sees.
// A decided row is dropped at once, before the refresh answers (the lead, 24 Nov 2026). So only a row that was never
// decided shows whether the 401 itself clears the rows: this test keeps one on the page until the 401 arrives.
import React from "react";
import { act, render, screen, fireEvent, waitFor } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDateTime: (s) => s }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));

import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import SyncConflictsCard from "./SyncConflictsCard";

const decided = { id: "sc_1", kind: "medication_log", item_label: "Bute", differences: ["notes"], queued_at: "2026-09-22T07:00:00Z", incoming_written_id: null };
const undecided = { ...decided, id: "sc_2", item_label: "Banamine" };

test("a 401 on a refresh clears a row that was never decided and says to sign in again, with no count and no stale note", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  let endRefresh;
  api.get.mockResolvedValueOnce({ data: { items: [decided, undecided], count: 2 } })
    .mockReturnValueOnce(new Promise((_resolve, reject) => { endRefresh = reject; }));   // the refresh after the decision
  api.post.mockResolvedValueOnce({ data: { status: "resolved" } });
  render(<SyncConflictsCard />);
  fireEvent.click(await screen.findByTestId("sync-conflict-keep-sc_1"));
  await waitFor(() => expect(screen.queryByTestId("sync-conflict-sc_1")).not.toBeInTheDocument());
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  // The decided row is gone, the refresh has not answered, and the other row is still shown: only the 401 can clear it.
  expect(screen.getByTestId("sync-conflict-sc_2")).toBeInTheDocument();
  expect(screen.getByTestId("sync-conflicts-count")).toHaveTextContent("1");
  expect(screen.queryByTestId("sync-conflicts-read-signed-out")).not.toBeInTheDocument();

  await act(async () => { endRefresh({ response: { status: 401 } }); });

  expect(screen.getByTestId("sync-conflicts-read-signed-out")).toHaveTextContent("Sign in again to see this.");
  expect(screen.queryByTestId("sync-conflict-sc_2")).not.toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflict-keep-sc_2")).not.toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflicts-count")).not.toBeInTheDocument();
  expect(screen.getByTestId("sync-conflicts-card")).not.toHaveTextContent("These field notes arrived");
  expect(screen.queryByTestId("sync-conflicts-stale")).not.toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflicts-checked")).not.toBeInTheDocument();
});
