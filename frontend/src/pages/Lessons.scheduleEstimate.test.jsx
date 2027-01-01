import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Lessons from "./Lessons";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "t1", barn_id: "b1", role: "trainer" } }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: String, fmtTime: String, track: jest.fn() }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({
  ready: true, status: "ready", update: jest.fn().mockResolvedValue(true),
  preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true),
  guardLocalLeave: (leave) => leave(),
}) }));
jest.mock("../components/TrainerPackagesPanel", () => () => null);
jest.mock("../components/ScheduleChangeProposalPanel", () => () => null);
jest.mock("../components/LessonRequestQueue", () => () => null);
jest.mock("../components/LessonOpeningsEditor", () => () => null);
jest.mock("../components/LessonHorseChoices", () => () => null);

test("the unsaved schedule shows only the current draft estimate until the trainer chooses Schedule", async () => {
  const reads = [];
  const path = "/lessons/allowance-preview";
  api.get.mockImplementation(async (url) => ({ data: url === "/riders" ? [{ id: "r1", full_name: "Ada" }] : [] }));
  api.post.mockImplementation((url, body) => {
    if (url === "/lessons") return Promise.resolve({ data: { id: "booked" } });
    if (url !== path) throw new Error("Unexpected request " + url);
    return new Promise(resolve => reads.push({ body, answer: status => resolve({ data: { allowance_preview: { status } } }) }));
  });
  render(<MemoryRouter initialEntries={["/lessons?rider=r1"]}><Lessons /></MemoryRouter>);
  const start = await screen.findByTestId("lessons-add-start_time");
  const selectTime = (value) => fireEvent.change(start, { target: { value } });
  await waitFor(() => expect(reads).toHaveLength(1));
  await act(async () => reads[0].answer("available"));
  expect(await screen.findByText("Allowance available for this lesson.")).toBeVisible();

  selectTime("2027-03-05T10:00");
  await waitFor(() => expect(reads).toHaveLength(2));
  expect(screen.queryByText("Allowance available for this lesson.")).toBeNull();
  selectTime("2027-03-06T10:00");
  await waitFor(() => expect(reads).toHaveLength(3));
  expect(reads[2].body).toMatchObject({ rider_id: "r1", start_time: new Date("2027-03-06T10:00").toISOString() });
  await act(async () => reads[2].answer("exhausted"));
  await act(async () => reads[1].answer("available"));
  expect(screen.getByText("Insufficient allowance for this lesson.")).toBeVisible();
  selectTime("2027-03-07T10:00");
  await waitFor(() => expect(reads).toHaveLength(4));
  await act(async () => reads[3].answer("unavailable"));
  expect(screen.getByText("Allowance estimate unavailable.")).toBeVisible();
  expect(api.post.mock.calls.map(([url]) => url)).toEqual([path, path, path, path]);

  fireEvent.click(screen.getByTestId("lessons-add-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/lessons", expect.objectContaining({
    rider_id: "r1", start_time: new Date("2027-03-07T10:00").toISOString(),
  }), expect.objectContaining({ headers: { "X-Editor-Request-ID": expect.any(String) } })));
  expect(api.post.mock.calls.filter(([url]) => url === "/lessons")).toHaveLength(1);
});
