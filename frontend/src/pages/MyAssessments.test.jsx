import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import MyAssessments from "./MyAssessments";
import { api } from "../lib/api";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, activeBarn: { get: () => null } }));

const show = () => render(<MemoryRouter initialEntries={["/my-assessments/r1"]}>
  <Routes><Route path="/my-assessments/:riderId" element={<MyAssessments />} /></Routes></MemoryRouter>);

beforeEach(() => { jest.clearAllMocks(); mockUser = { id: "g1", role: "parent", barn_id: "barn" }; });

test("a guardian sees the full record: standing, ratings, notes and corrections", async () => {
  api.get.mockResolvedValue({ data: { rider_id: "r1", reader: "guardian", note: "Not a riding clearance.",
    standing: [{ discipline: "jumping", level: 2, status: "mastered", achieved: true, achieved_on: "2026-10-28", mastered_on: "2026-10-29",
      skills: [{ index: 0, text: "Small grid (45 cm)", status: "mastered", achieved_on: "2026-10-28", mastered_on: "2026-10-29" }] },
      { discipline: "dressage", level: 2, status: "achieved", achieved: true, achieved_on: "2026-10-29", mastered_on: null,
        skills: [{ index: 0, text: "Halts square", status: "achieved", achieved_on: "2026-10-29", mastered_on: null },
          { index: 1, text: "Rides a circle", status: "not_yet", achieved_on: null, mastered_on: null }] },
      { discipline: "flatwork", level: 1, status: "not_yet", achieved: false, achieved_on: null, mastered_on: null, skills: [] }],
    assessments: [{ id: "a2", current: true, version: 2, correction_reason: "Recheck", discipline: "jumping", level: 2, date: "2026-10-29",
      assessor_name: "Taylor", criteria: [{ index: 0, text: "Small grid (45 cm)", rating: "developing", note: "Rushed" }] },
    { id: "a1", current: false, version: 1, discipline: "jumping", level: 2, date: "2026-10-29", criteria: [{ index: 0, text: "Old", rating: "secure" }] }] } });
  show();
  // Founder C33 (2 Nov): each level and skill says Achieved or Mastered with its day, or Not yet; no counts.
  expect(await screen.findByText(/^Jumping level 2: Mastered, /)).toBeInTheDocument();
  expect(screen.getByText(/^Dressage level 2: Achieved, /)).toBeInTheDocument();
  expect(screen.getByText(/^Flatwork level 1: Not yet$/)).toBeInTheDocument();
  expect(screen.getByText(/^Halts square: Achieved, /)).toBeInTheDocument();
  expect(screen.getByText(/^Rides a circle: Not yet$/)).toBeInTheDocument();
  expect(screen.getByText(/^Small grid \(45 cm\): Mastered, /)).toBeInTheDocument();
  expect(screen.getByText(/Rushed/)).toBeInTheDocument();
  expect(screen.getByText(/corrected \(version 2\): Recheck/)).toBeInTheDocument();
  expect(screen.queryByText("Old")).not.toBeInTheDocument();  // earlier versions are not the record shown
  expect(api.get).toHaveBeenCalledWith("/my-assessments/r1", expect.objectContaining({ _expectedUser: "g1" }));
});

test("a minor's own login sees the levels achieved only", async () => {
  mockUser = { id: "m1", role: "rider", barn_id: "barn", minor_status: "minor_13_to_17" };
  api.get.mockResolvedValue({ data: { rider_id: "r1", reader: "rider", note: "EquineSync's own rubric.",
    levels_achieved: [{ discipline: "jumping", discipline_label: "Jumping", level: 2, status: "mastered", achieved_on: "2026-10-28",
      mastered_on: "2026-10-29", height_cm: 50 }, { discipline: "dressage", discipline_label: "Dressage", level: 1, status: "achieved",
      achieved_on: "2026-10-29", mastered_on: null }] } });
  show();
  expect(await screen.findByText(/^Jumping level 2 at 50 cm: Mastered, /)).toBeInTheDocument();  // C39: the height it stands at
  expect(screen.getByText(/^Dressage level 1: Achieved, /)).toBeInTheDocument();
  expect(screen.queryByText(/Not yet|Standing|Developing|Secure/)).not.toBeInTheDocument();
});

test("a reader the server refuses sees that nothing is available, not an error", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  show();
  expect(await screen.findByText("No assessments are available for this rider.")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});
