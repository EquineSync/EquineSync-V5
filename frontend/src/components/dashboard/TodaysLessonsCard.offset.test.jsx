// FF-01-R003 (R003-3). The independent review at fbfa76ea, and the lead (23 Nov 2026): the server writes an aware
// start_at by isoformat(), so a stored "Z" or a space separator reaches the card as "+00:00". The card reads that form
// as an instant, in barn time and in time order. (Its own file, so the card's other tests, and the mutants they catch,
// are unchanged.)
import React from "react";
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

jest.mock("../../lib/api", () => ({ api: { get: jest.fn() }, activeBarn: { get: () => null } }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "me", role: "barn_manager", barn_id: "synthetic-barn" } }) }));
import { api } from "../../lib/api";
import TodayForYou from "./TodayForYou";

const DAY = { timezone: "America/Denver", local_date: "2026-11-23", groups: {} };
const lesson = (id, start_at) => ({ id, start_time: start_at, start_at, rider_name: `Rider ${id}`, trainer_name: "Coach" });

test("a start written with +00:00 reads as its instant, in barn time and in time order", async () => {
  api.get.mockImplementation((path) => (path === "/tasks/today" ? Promise.resolve({ data: DAY })
    : path === "/lessons" ? Promise.resolve({ data: [lesson("late", "2026-11-23T23:00:00+00:00"),
      lesson("early", "2026-11-23T17:00:00+00:00")] })
      : Promise.reject(new Error(`unexpected ${path}`))));
  render(<MemoryRouter><TodayForYou /></MemoryRouter>);
  await act(async () => {});
  const ids = [...screen.getByTestId("todays-lessons-card").querySelectorAll("[data-testid^='todays-lesson-']")]
    .map((row) => row.dataset.testid.replace("todays-lesson-", ""));
  expect(ids).toEqual(["early", "late"]);
  expect(screen.getByTestId("todays-lesson-early")).toHaveTextContent(/10:00\sAM/);
  expect(screen.getByTestId("todays-lesson-early")).not.toHaveTextContent("could not be read");
});
