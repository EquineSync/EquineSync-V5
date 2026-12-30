// G-149: Schedule Lesson lets a booker who isn't a trainer choose one of the barn's trainers, or nobody yet.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

const mockPreserve = jest.fn();
let mockDraft;
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), warning: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s, fmtTime: (s) => s, track: jest.fn() }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../components/TrainerPackagesPanel", () => () => null);
jest.mock("../lib/writeQueue", () => ({ enqueue: jest.fn() }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: (options) => ((mockDraft = options), {
  ready: true, status: "ready", preserve: mockPreserve, update: async () => true, complete: async () => true,
  guardLeave: (f) => f(), guardLocalLeave: (f) => f(),
}) }));
// The sheet's select is a pop-up list; a native one shows the same label, value and options.
jest.mock("../components/onboarding/FormPrimitives", () => ({
  ...jest.requireActual("../components/onboarding/FormPrimitives"),
  Select: ({ label, value, onChange, options, testid }) => <label>{label}
    <select data-testid={testid} value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="">Choose…</option>
      {options.map((o) => <option key={o.v} value={o.v}>{o.l}</option>)}
    </select></label>,
}));

import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import Lessons from "./Lessons";

const TRAINERS = [
  { id: "t1", full_name: "Tess Trainer", role: "trainer" },
  { id: "t2", full_name: "Theo Trainer", role: "trainer" },
];
// The staff directory lists home staff of every role; the trainer directory adds a trainer who visits.
const STAFF = [...TRAINERS, { id: "g1", full_name: "Gail Groom", role: "groom" }, { id: "m1", full_name: "Mona Manager", role: "barn_manager" }];
const VISITING = { id: "v1", full_name: "Vera Visiting", role: "trainer" };
const sheet = () => within(screen.getByTestId("lessons-add-sheet"));
const trainerField = () => sheet().getByLabelText("Trainer");
const choose = async (name, value) => {
  await sheet().findByRole("option", { name });
  fireEvent.change(trainerField(), { target: { value } });
};
const posted = () => api.post.mock.calls.find(([url]) => url === "/lessons")[1];

async function openForm(role) {
  useAuth.mockReturnValue({ user: { id: role === "trainer" ? "t1" : "m1", role, barn_id: "b1" } });
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  await waitFor(() => expect(screen.getByTestId("lessons-add-btn")).toBeEnabled());
  fireEvent.click(screen.getByTestId("lessons-add-btn"));
  await waitFor(() => expect(within(sheet().getByLabelText("Rider")).getByRole("option", { name: "Riley" })).toBeInTheDocument());
  fireEvent.change(sheet().getByLabelText("Rider"), { target: { value: "r1" } });
}
async function book() {
  fireEvent.click(sheet().getByRole("button", { name: "Schedule" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
}

beforeEach(() => {
  jest.clearAllMocks();
  mockPreserve.mockResolvedValue(true);
  api.get.mockImplementation(async (url) => ({ data: {
    "/riders": [{ id: "r1", full_name: "Riley", minor_status: "adult" }],
    "/horses": [{ id: "h1", name: "Comet" }],
    "/staff-portal/staff-directory": { items: STAFF },
    "/trainer/directory": { items: [...TRAINERS, VISITING] },
  }[url] || [] }));
  api.post.mockResolvedValue({ data: { id: "l1" } });
});

test.each(["barn_manager", "admin"])("G-149 %s is offered the barn's trainers, one who visits included, and no other staff", async (role) => {
  await openForm(role);
  expect(sheet().queryByLabelText("Trainer")).toBeInTheDocument();
  await waitFor(() => expect(within(trainerField()).getAllByRole("option").map((o) => o.textContent))
    .toEqual(["Choose…", "Choose a trainer", "Tess Trainer (trainer)", "Theo Trainer (trainer)", "Vera Visiting (trainer)"]));
});

test("G-149 the chosen trainer is sent with the lesson and held in its draft", async () => {
  await openForm("barn_manager");
  await choose("Theo Trainer (trainer)", "t2");
  await book();
  expect(posted()).toMatchObject({ rider_id: "r1", trainer_id: "t2" });
  expect(mockPreserve.mock.calls[0][0].form.trainer_id).toBe("t2");
});

test("G-149 a lesson booked with the trainer left alone names no trainer", async () => {
  await openForm("barn_manager");
  await sheet().findByRole("option", { name: "Tess Trainer (trainer)" });
  await book();
  expect(posted().trainer_id ?? null).toBeNull();
});

test("G-149 a trainer chosen and then taken back is not sent", async () => {
  await openForm("admin");
  await choose("Tess Trainer (trainer)", "t1");
  await choose("Choose a trainer", "__none__");
  await book();
  expect(posted().trainer_id ?? null).toBeNull();
});

test("G-149 a manager can still book when the trainers can't be read", async () => {
  const read = api.get.getMockImplementation();
  api.get.mockImplementation((url) => (url === "/trainer/directory" ? Promise.reject({ response: { status: 403 } }) : read(url)));
  await openForm("barn_manager");
  expect(within(trainerField()).getAllByRole("option").map((o) => o.textContent)).toEqual(["Choose…", "Choose a trainer"]);
  expect(sheet().getByRole("alert")).toBeEmptyDOMElement();
  await book();
  expect(posted()).toMatchObject({ rider_id: "r1", trainer_id: null });
});

test("G-149 a barn owner, whom the trainer directory refuses, has no trainer field and never asks it", async () => {
  await openForm("barn_owner");
  expect(sheet().queryByLabelText("Trainer")).toBeNull();
  expect(api.get.mock.calls.map(([url]) => url)).not.toContain("/trainer/directory");
});

test("G-149 a trainer booking their own lesson is not asked who teaches it", async () => {
  await openForm("trainer");
  expect(sheet().queryByLabelText("Trainer")).toBeNull();
  await book();
  expect(posted().trainer_id ?? null).toBeNull();
});

test("G-149 a saved form that named another trainer is not sent once its author is a trainer", async () => {
  await openForm("trainer");
  act(() => mockDraft.onRestore({ form: { rider_id: "r1", trainer_id: "t2", start_time: "2026-10-19T10:00", duration_min: 60 } }));
  await book();
  expect(posted()).toMatchObject({ rider_id: "r1", trainer_id: null });
});
