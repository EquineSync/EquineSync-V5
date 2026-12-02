import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import TrainingProgramUpdatePreviews from "./TrainingProgramUpdatePreviews";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "trainer", role: "trainer", barn_id: "barn" } }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, activeBarn: { get: () => "barn" } }));
const today = "2026-10-10";
const earlier = "2026-10-09";
const work = { id: "w", horse_id: "h", enrollment_id: "enr-a", date: today, state: "completed", slot: 1, completion: { brief_update: { state: "accepted" } } };
const choicePath = "/horses/h/training-update-options";
function choiceReads(getRows, shown) {
  api.get.mockImplementation(async (url, config) => {
    if (url === "/training/loggable-horses") return { data: { date: today } };
    if (url === "/training-work/w/owner-update/preview") return { data: shown };
    const date = config.params.date;
    const rows = await getRows(date);
    if (url === choicePath) return { data: { date, horse_id: "h", truncated: false,
      items: rows.map(({ id, enrollment_id, date, slot }) => ({ id, enrollment_id, date, slot })) } };
    if (url === "/training-work/queue") return { data: { date, truncated: false, settled_for_this_day: rows } };
    throw new Error("Unexpected request");
  });
}
const owner = { user_id: "alex", name: "Alex" };
const preview = { work_id: work.id, date: today, text: "Trot work.", preview_version: "digest", audience: [owner],
  in_app_audience: { owners: [owner], wards: [], reader_count: 1 } };
beforeEach(() => api.get.mockReset());
test("changing the session date keeps keyboard focus and clears the older day's preview while the next queue loads", async () => {
  let finish;
  choiceReads(date => date === today ? [work] : new Promise(resolve => { finish = resolve; }), preview);
  render(<TrainingProgramUpdatePreviews horseId="h" />);
  fireEvent.click(await screen.findByRole("button", { name: /preview update for session/i }));
  await screen.findByText(preview.text);
  const date = screen.getByLabelText("Session date");
  date.focus();
  fireEvent.change(date, { target: { value: earlier } });
  expect(document.activeElement).toBe(date);
  expect(date).toHaveValue(earlier);
  expect(screen.queryByText(preview.text)).toBeNull();
  expect(screen.getByText("Loading owner update previews…")).toBeInTheDocument();
  expect(api.get).toHaveBeenLastCalledWith(choicePath, expect.objectContaining({ params: { date: earlier } }));
  await act(async () => finish([]));
  expect(document.activeElement).toBe(date);
  expect(await screen.findByText(/no updates are ready/i)).toBeInTheDocument();
});
test.each([["another session", { work_id: "wrong" }], ["another day", { date: earlier }]])(
  "a structurally complete preview from %s cannot be shown even with a version and a named audience", async (_label, mismatch) => {
    choiceReads(() => [work], { ...preview, ...mismatch });
    render(<TrainingProgramUpdatePreviews horseId="h" />);
    fireEvent.click(await screen.findByRole("button", { name: /preview update for session/i }));
    await waitFor(() => expect(screen.queryByText("The preview could not be loaded.")).toBeInTheDocument());
    expect(screen.queryByText(preview.text)).toBeNull();
  }
);
