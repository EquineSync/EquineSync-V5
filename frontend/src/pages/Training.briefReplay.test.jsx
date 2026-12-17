import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import Training from "./Training";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn() }, fmtDate: value => value }));
jest.mock("../components/QuickAddSheet", () => () => null);
jest.mock("../components/TrainingLogDraft", () => () => null);

const trainer = { id: "trainer-a", role: "trainer", barn_id: "barn-a" };
const scope = { _expectedUser: trainer.id, _expectedBarn: trainer.barn_id };
const date = "2026-11-23";
const suggestion = date + ": hand walk.";
const initialNotes = "Private observations from the arena.";
const work = {
  id: "work-a", enrollment_id: "enrollment-a", program_id: "program-a", trainer_user_id: trainer.id,
  horse_id: "horse-a", date, slot: 1, version: 2, state: "completed", planned_category: "ride",
  created_at: "2026-11-22T18:00:00Z", created_by_user_id: trainer.id, exception: null,
  goal_links: [], goal_link_history: [], corrections: [], suggested_update: suggestion,
  completion: {
    performer_user_id: "trainer-b", recorded_by_user_id: trainer.id, recorded_at: date + "T18:00:00Z",
    segments: [{ category: "hand_walk", measured_minutes: null }], notes: initialNotes,
    notes_pending: false, brief_update: null,
  },
};
const path = "/training-work/work-a/brief-update";
const accepted = {
  state: "accepted", text: suggestion, published: false, stale: false,
  decided_at: date + "T18:01:00Z", decided_by_user_id: trainer.id,
};

async function openCompletedSession() {
  useAuth.mockReturnValue({ user: trainer });
  api.get.mockImplementation(async (url, config) => {
    switch (url) {
      case "/training": return { data: [] };
      case "/horses": return { data: [{ id: work.horse_id, name: "Comet" }] };
      case "/staff-portal/staff-directory": throw Object.assign(new Error("Refused"), { response: { status: 403 } });
      case "/trainer/directory": return { data: { items: [
        { id: trainer.id, full_name: "Avery", role: "trainer" },
        { id: "trainer-b", full_name: "Robin", role: "trainer" },
      ] } };
      case "/training-programs": return { data: { items: [{
        id: work.program_id, trainer_user_id: trainer.id, status: "active", version: 2, terms_version: 1,
        terms: { name: "Arena work", commitment: { sessions_per_week: 1, days: ["mon"] },
          update_cadence: "weekly", exception_policy: "Review cancelled sessions." },
      }] } };
      case "/training/loggable-horses": return { data: { date, restricted: false, horse_ids: null } };
      case "/training-work/queue": return { data: {
        date: config.params.date, open: [], outside_enrollment: [], truncated: false,
        settled_for_this_day: config.params.date === date ? [work] : [],
      } };
      default: throw new Error("Unexpected read: " + url);
    }
  });
  render(<MemoryRouter initialEntries={["/training"]}><Training /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "Training work" }));
  fireEvent.click(await screen.findByRole("button", { name: /Review session for Comet/ }));
  expect(await screen.findByLabelText("Brief update text")).toHaveValue(suggestion);
}

const acceptSuggestion = () => act(async () => {
  fireEvent.click(screen.getByRole("button", { name: "Accept brief update" }));
});

beforeEach(() => jest.resetAllMocks());

test("R005 accepting the displayed suggestion records only a private brief decision on the completed work", async () => {
  await openCompletedSession();
  api.post.mockResolvedValue({ data: {
    ...work, version: 3, completion: { ...work.completion, brief_update: accepted },
  } });
  await acceptSuggestion();

  expect(api.post.mock.calls).toHaveLength(1);
  const [[url, body, config]] = api.post.mock.calls;
  expect([url, config]).toEqual([path, scope]);
  const { text, ...command } = body;
  expect(command).toEqual({ request_id: expect.any(String), version: work.version, decision: "accept" });
  expect([undefined, suggestion]).toContain(text);
  expect(api.put).not.toHaveBeenCalled();
  expect(screen.getByText("Brief update accepted.")).toHaveFocus();
  expect(screen.queryByRole("button", { name: "Accept brief update" })).not.toBeInTheDocument();
});

test("R005 replay after a notes correction requires another brief decision without confirming current acceptance", async () => {
  await openCompletedSession();
  // The first decision committed, its reply was lost, and management corrected the recorded notes.
  // The route returns current work on replay, with the original decision text now marked stale.
  const correctedNotes = "Corrected private observations.";
  const corrected = {
    ...work, version: 4,
    completion: { ...work.completion, notes: correctedNotes, brief_update: { ...accepted, stale: true } },
    corrections: [{ record: "completion", field: "notes", old: initialNotes, new: correctedNotes,
      reason: "Checked the session log.", by_user_id: "manager-a", at: date + "T18:02:00Z" }],
  };
  api.post.mockRejectedValueOnce(new Error("Response lost")).mockResolvedValueOnce({ data: corrected });
  await acceptSuggestion();
  expect(screen.getByText("The save could not be confirmed. Try again.")).toBeVisible();
  await acceptSuggestion();

  expect(api.post.mock.calls).toHaveLength(2);
  expect(api.post.mock.calls[1]).toEqual(api.post.mock.calls[0]);
  expect(api.post.mock.calls[1]).toEqual([path,
    expect.objectContaining({ decision: "accept", version: work.version, request_id: expect.any(String) }), scope]);
  expect(api.put).not.toHaveBeenCalled();
  expect(screen.queryByText("Brief update accepted.")).not.toBeInTheDocument();
  expect(screen.getByText(/review.*again/i)).toBeVisible();
});
