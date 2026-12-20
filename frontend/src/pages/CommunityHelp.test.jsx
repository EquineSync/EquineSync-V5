jest.mock("../hooks/useCareRead",()=>({__esModule:true,default:()=>require("../lib/api").api.get}));
// F-35-9 (7 Oct 2026): the member board referenced the page's loader by a
// name it did not have, so every opted-in member's view of /community-help
// crashed to a white page. This renders the page as an opted-in owner with
// one task on the board.
import React from "react";
const mockCareExecute = jest.fn();
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: options => ({
  disabled: false, locked: false, pending: null, busy: false, recovery: { status: "inactive" }, requestConfig: {}, capture: () => () => true,
  guardLeave: action => action(), refreshSource: async () => true, setError: () => {}, execute: async (action, data) => { const result = await mockCareExecute(action, data); if (result) await options.onSuccess?.(result.data, action); return result; }
}) }));
beforeEach(() => { mockCareExecute.mockReset(); mockCareExecute.mockResolvedValue({ data: { ok: true } }); });

import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn(), put: jest.fn() } };
});
import { api } from "../lib/api";
import { toast } from "sonner";
import { useAuth } from "../context/AuthContext";
import CommunityHelp from "./CommunityHelp";

const settings = {
  facility: { enabled: true, updated_at: "2026-10-07T12:14:11Z" },
  trainer_programs: [],
  my_trainer_program: null,
  membership: { eligible: true, opted_in: true, opted_in_at: "2026-10-07T12:20:00Z" },
  scope: { mode: "facility", covered_by: "facility", horse_ids: null, trainer_user_ids: [] },
  policy: { routine_task_categories: ["feed"], routine_custom_types: [], excluded_task_categories: ["vet"] },
  can_manage_facility: false,
};
const board = {
  scope: { ...settings.scope, opted_in: true },
  horses: { "horse-1": "Valencia" },
  alertable_horses: [{ id: "horse-1", name: "Valencia" }],
  tasks: [{ id: "t-1", title: "Morning feed · Valencia", category: "feed", routine_care_type: null,
            linked_horse_ids: ["horse-1"], scheduled_at: "2026-10-07T12:00:00Z", status: "scheduled",
            community_review_state: null }],
  my_reports: [],
  my_alerts: [],
};

test("an opted-in owner sees the board with today's task, not a white page", async () => {
  useAuth.mockReturnValue({ user: { id: "owner-1", role: "horse_owner", barn_id: "barn-1" } });
  api.get.mockImplementation((url) => Promise.resolve({ data:
    url === "/community-help/settings" ? settings : url === "/community-help/board" ? board : [] }));

  render(<MemoryRouter><CommunityHelp /></MemoryRouter>);

  expect(await screen.findByTestId("community-help-board")).toHaveTextContent("Morning feed · Valencia");
  expect(screen.getByText(/Send an alert/i)).toBeInTheDocument();
});

test("a task the member reads but doesn't report shows no report controls (founder C103)", async () => {
  useAuth.mockReturnValue({ user: { id: "teen-1", role: "rider", barn_id: "barn-1" } });
  const readOnly = { ...board, report_task_ids: [], can_alert: false, alertable_horses: [],
    tasks: [{ ...board.tasks[0], community_review_state: "pending" }] };   // someone else's report: not "yours"
  api.get.mockImplementation((url) => Promise.resolve({ data:
    url === "/community-help/settings" ? settings : url === "/community-help/board" ? readOnly : [] }));

  render(<MemoryRouter><CommunityHelp /></MemoryRouter>);

  expect(await screen.findByTestId("community-help-not-yours-t-1")).toHaveTextContent("Your guardian or the barn reports this one.");
  expect(screen.getByTestId("community-help-board")).toHaveTextContent("Morning feed · Valencia");
  expect(screen.queryByRole("button", { name: /I did this/i })).not.toBeInTheDocument();
  expect(screen.getByTestId("community-help-board")).not.toHaveTextContent("Your report is waiting");
  expect(screen.getByTestId("community-help-alert-closed")).toHaveTextContent("Your guardian or the barn sends alerts");
});

test("management can run the escalation check from the page (F-35-11)", async () => {
  useAuth.mockReturnValue({ user: { id: "mgr-1", role: "barn_manager", barn_id: "barn-1" } });
  api.get.mockImplementation((url) => Promise.resolve({ data:
    url === "/community-help/settings" ? { ...settings, membership: { eligible: false }, can_manage_facility: true }
    : url === "/community-help/review-queue" ? { reports: [], alerts: [], acknowledged: [], history: [], horses: {}, counts: { pending_reports: 0, open_alerts: 0 }, escalation: { automation_enabled: false } }
    : [] }));
  api.post.mockResolvedValue({ data: { stats: { scanned: 1, escalated: 0 }, escalated: [], automation_enabled: false } });

  render(<MemoryRouter><CommunityHelp /></MemoryRouter>);

  await userEvent.click(await screen.findByTestId("community-help-run-escalations"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/community-help/escalations/run", {}));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Checked 1 open alert; none past 24 hours."));
});

test("with community_help_v2 a report says when it was done, and the member has views", async () => {
  useAuth.mockReturnValue({ user: { id: "owner-1", role: "horse_owner", barn_id: "barn-1" } });
  const mine = [{ id: "r1", task_title: "Evening hay", status: "approved", performed_at: "2026-10-06T22:00:00Z" },
                { id: "r2", task_title: "Water", status: "pending_community_review" }];
  api.get.mockImplementation((url) => Promise.resolve({ data:
    url === "/community-help/settings" ? settings
    : url === "/community-help/board" ? { ...board, my_reports: mine }
    : url === "/community-help/capabilities" ? { v2: true, views: ["available", "mine", "helped"], unavailable: { photos: "Photos are not available yet." } }
    : [] }));
  render(<MemoryRouter><CommunityHelp /></MemoryRouter>);
  await screen.findByTestId("community-help-done-at-t-1");
  // The time starts empty: nothing is sent until the member says when.
  await userEvent.click(screen.getByTestId("community-help-report-t-1"));
  expect(toast.error).toHaveBeenCalledWith("Say when you did it.");
  expect(mockCareExecute).not.toHaveBeenCalled();
  await userEvent.click(screen.getByTestId("community-help-done-now-t-1"));
  await userEvent.click(screen.getByTestId("community-help-report-t-1"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalled());
  expect(mockCareExecute.mock.calls[0][1].performed_at).toMatch(/Z$/);
  expect(screen.getByTestId("community-help-unavailable")).toHaveTextContent("Photos are not available yet.");
  await userEvent.click(screen.getByTestId("community-help-tab-helped"));
  const helped = await screen.findByTestId("community-help-view-helped");
  expect(helped).toHaveTextContent("Evening hay");
  expect(helped).not.toHaveTextContent("Water");
});

// B24/B26 re-check, 9 Dec 2026: "the member sees this note" is what the reviewer is told, and only the bell showed it.
const decided = [
  { id: "r1", task_id: "t-8", task_title: "Evening hay", status: "rejected", reviewed_by_name: "Sam Reed", review_note: "The far paddock still has no hay." },
  { id: "r2", task_id: "t-9", task_title: "Water", status: "pending_community_review", review_note: null,
    appeal: { reason: "I filled both", previous_decision: "rejected", previous_note: "One trough was empty." } },
  { id: "r3", task_id: "t-7", task_title: "Mucking", status: "approved", review_note: "Recorded for the barn's file." },
];
const asMember = (more, v2 = false) => {
  useAuth.mockReturnValue({ user: { id: "owner-1", role: "horse_owner", barn_id: "barn-1" } });
  api.get.mockImplementation((url) => Promise.resolve({ data:
    url === "/community-help/settings" ? settings : url === "/community-help/board" ? { ...board, ...more }
    : url === "/community-help/capabilities" ? { v2, unavailable: {} } : [] }));
  render(<MemoryRouter initialEntries={[v2 ? "/community-help?view=mine" : "/community-help"]}><CommunityHelp /></MemoryRouter>);
};

test.each([["My activity", false, "community-help-my-activity"], ["My reports", true, "community-help-view-mine"]])(
  "%s shows the member why a report was not approved, and nothing of an approval's note", async (_name, v2, place) => {
    asMember({ my_reports: decided }, v2);
    const list = await screen.findByTestId(place);
    expect(screen.getByTestId("community-help-why-r1")).toHaveTextContent("Not approved by Sam Reed: “The far paddock still has no hay.”");
    expect(screen.getByTestId("community-help-why-r2")).toHaveTextContent("First decision, not approved: “One trough was empty.”");
    // Nobody tells the reviewer that the member reads an approval's note.
    expect(list).toHaveTextContent("Mucking");
    expect(list).not.toHaveTextContent("Recorded for the barn's file.");
  });

test("a waiting report is called yours only when it is", async () => {
  const waiting = (id) => ({ ...board.tasks[0], id, title: `Feed ${id}`, community_review_state: "pending" });
  asMember({ tasks: [waiting("t-1"), waiting("t-2")], report_task_ids: ["t-1", "t-2"], my_pending_task_ids: ["t-1"] });
  expect(await screen.findByTestId("community-help-task-t-1")).toHaveTextContent("Your report is waiting for a trainer or barn manager.");
  const other = screen.getByTestId("community-help-task-t-2");
  expect(other).not.toHaveTextContent("Your report");
  expect(other).toHaveTextContent("A report on this task is already waiting for a trainer or barn manager.");
  expect(other).toHaveTextContent("It is not on the official record until they approve it.");
});
