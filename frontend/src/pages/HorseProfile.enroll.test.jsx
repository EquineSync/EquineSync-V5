// FF-13-R001 C3: the horse page hands the signed-in person to the Training tab's programs panel, so management and a
// program's trainer are offered Enroll in Program there. Without the person the panel offers it to no one
// (TrainingEnrollmentsPanel), which its own tests, rendering the panel alone, would not notice.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import HorseProfile from "./HorseProfile";
import { api } from "../lib/api";

let mockPerson;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockPerson }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => "barn" } }));

const horse = { id: "juniper", name: "Juniper", status: "active" };
const enrollments = { horse_id: horse.id, items: [], note: "Enrollment is not ownership. Nothing here charges or changes a fee." };
beforeEach(() => {
  api.post.mockReset();
  api.get.mockReset().mockImplementation((url) => {
    if (url === "/horses/juniper") return Promise.resolve({ data: horse });
    if (url === "/horses/juniper/training-enrollments") return Promise.resolve({ data: enrollments });
    if (url.endsWith("horse_id=juniper")) return Promise.resolve({ data: [] });
    return Promise.reject({ response: { status: 404, data: { detail: "Not found" } } });
  });
});
const page = (role) => {
  mockPerson = { id: "viewer", role, barn_id: "barn" };
  return render(<MemoryRouter initialEntries={["/horses/juniper?tab=training"]}>
    <Routes><Route path="/horses/:id" element={<HorseProfile />} /></Routes></MemoryRouter>);
};
const programReads = () => api.get.mock.calls.filter(([url]) => url === "/training-programs").length;

test.each(["trainer", "barn_manager"])("on the Training tab a %s is offered Enroll in Program, and no program list is read until it opens", async (role) => {
  page(role);
  expect(await screen.findByTestId("training-enroll-open")).toBeInTheDocument();
  expect(programReads()).toBe(0);
});

test("on the Training tab a groom reads the horse's programs but is not offered Enroll in Program", async () => {
  page("groom");
  expect(await screen.findByTestId("training-enrollments-panel")).toBeInTheDocument();
  expect(screen.queryByTestId("training-enroll-open")).not.toBeInTheDocument();
});
