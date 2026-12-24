// FF-06-R010 (a): the horse profile editor sends a request id and the value it read of each field it changes, never
// overwrites what someone else changed (it shows their value and saves nothing until the person chooses), and lands a
// save whose answer was lost once.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import HorseProfileEdit, { LOST, offersProfileEdit } from "./HorseProfileEdit";
import { api } from "../lib/api";

let mockUser = { id: "u-1", role: "trainer", barn_id: "barn-a" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), patch: jest.fn() }, activeBarn: { get: () => null } }));
jest.mock("../components/BackLink", () => ({ fallback }) => <div data-testid="stub-back">{fallback}</div>);

const HORSE = { id: "h-1", name: "Bella", discipline: "Hunter", allergies: ["hay"], insurance: null, status: "active",
  wellness_score: 8, training_goals: "Flying changes" };
const REQUEST_ID = /^[A-Za-z0-9_.:-]{8,128}$/;
const CHANGED = "Someone changed this horse since you opened it. Review their change, then save again.";
const lost = () => Promise.reject(new Error("Network Error"));
const answer = (status, detail) => Promise.reject({ response: { status, data: { detail } } });

const mount = () => render(
  <MemoryRouter initialEntries={["/horses/h-1/edit"]}>
    <Routes><Route path="/horses/:id/edit" element={<HorseProfileEdit />} /></Routes>
  </MemoryRouter>,
);
const field = (label) => screen.getByLabelText(label);
const type = (label, value) => fireEvent.change(field(label), { target: { value } });
const save = () => fireEvent.click(screen.getByTestId("horse-profile-edit-save"));
const sentBody = (n) => api.patch.mock.calls[n][1];

beforeEach(() => {
  mockUser = { id: "u-1", role: "trainer", barn_id: "barn-a" };
  api.get.mockReset(); api.patch.mockReset();
  api.get.mockImplementation(() => Promise.resolve({ data: HORSE }));
});

test("a save sends only the fields it changes, each with the value this page read, and a request id", async () => {
  api.patch.mockImplementation((url, body) => Promise.resolve({ data: { ...HORSE, discipline: body.discipline, allergies: body.allergies } }));
  mount();
  await screen.findByTestId("horse-profile-edit-name");
  expect(field("Discipline")).toHaveValue("Hunter");
  expect(field("Allergies")).toHaveValue("hay");
  type("Discipline", "Jumper");
  type("Allergies", "hay, oats ,");
  save();
  expect(await screen.findByTestId("horse-profile-edit-saved")).toHaveTextContent("Saved.");
  expect(api.patch).toHaveBeenCalledTimes(1);
  expect(api.patch.mock.calls[0][0]).toBe("/horses/h-1");
  const { request_id: requestId, ...body } = sentBody(0);
  expect(requestId).toMatch(REQUEST_ID);
  expect(body).toEqual({ discipline: "Jumper", allergies: ["hay", "oats"], base: { discipline: "Hunter", allergies: ["hay"] } });
  expect(field("Allergies")).toHaveValue("hay, oats");
});

test("a field left as it was read is not sent, and nothing changed sends nothing", async () => {
  mount();
  await screen.findByTestId("horse-profile-edit-name");
  expect(screen.getByTestId("horse-profile-edit-save")).toBeDisabled();
  type("Insurance", "Equine Mutual");
  type("Insurance", "");
  expect(screen.getByTestId("horse-profile-edit-save")).toBeDisabled();
  expect(api.patch).not.toHaveBeenCalled();
});

test("a save whose answer didn't arrive says so, and sending it again is the same request", async () => {
  api.patch.mockImplementationOnce(lost).mockImplementationOnce(() => answer(503, "Service unavailable"))
    .mockImplementationOnce(() => Promise.resolve({ data: { ...HORSE, discipline: "Jumper" } }));
  mount();
  await screen.findByTestId("horse-profile-edit-name");
  type("Discipline", "Jumper");
  save();
  expect(await screen.findByTestId("horse-profile-edit-error")).toHaveTextContent(LOST);
  save();
  await waitFor(() => expect(api.patch).toHaveBeenCalledTimes(2));
  expect(await screen.findByTestId("horse-profile-edit-error")).toHaveTextContent(LOST);
  save();
  expect(await screen.findByTestId("horse-profile-edit-saved")).toBeInTheDocument();
  expect(sentBody(1)).toEqual(sentBody(0));
  expect(sentBody(2)).toEqual(sentBody(0));
});

test("a different change after a lost answer is a new request", async () => {
  api.patch.mockImplementationOnce(lost).mockImplementationOnce(() => Promise.resolve({ data: { ...HORSE, discipline: "Eventing" } }));
  mount();
  await screen.findByTestId("horse-profile-edit-name");
  type("Discipline", "Jumper");
  save();
  await screen.findByTestId("horse-profile-edit-error");
  type("Discipline", "Eventing");
  save();
  await screen.findByTestId("horse-profile-edit-saved");
  expect(sentBody(1).request_id).not.toBe(sentBody(0).request_id);
  expect(sentBody(1).discipline).toBe("Eventing");
});

test("a save the server couldn't decide just now goes again as the same request", async () => {
  api.patch.mockImplementationOnce(() => answer(409, { code: "horse_profile_retry", message: "This horse could not be saved just now. Try again." }))
    .mockImplementationOnce(() => Promise.resolve({ data: { ...HORSE, discipline: "Jumper" } }));
  mount();
  await screen.findByTestId("horse-profile-edit-name");
  type("Discipline", "Jumper");
  save();
  expect(await screen.findByTestId("horse-profile-edit-error")).toHaveTextContent("This horse could not be saved just now. Try again.");
  save();
  await screen.findByTestId("horse-profile-edit-saved");
  expect(sentBody(1).request_id).toBe(sentBody(0).request_id);
});

const CONFLICT = { code: "horse_profile_changed", changed_fields: ["discipline"], current: { discipline: "Dressage" }, message: CHANGED };

test("someone else's change is shown, with what was typed, and nothing is saved until a choice", async () => {
  api.patch.mockImplementationOnce(() => answer(409, CONFLICT));
  mount();
  await screen.findByTestId("horse-profile-edit-name");
  type("Discipline", "Jumper");
  save();
  const conflict = await screen.findByTestId("horse-profile-conflict");
  expect(conflict).toHaveTextContent(CHANGED);
  expect(screen.getByTestId("horse-profile-conflict-discipline")).toHaveTextContent("Discipline");
  expect(screen.getByTestId("horse-profile-conflict-discipline")).toHaveTextContent("Now: Dressage");
  expect(screen.getByTestId("horse-profile-conflict-discipline")).toHaveTextContent("Yours: Jumper");
  expect(screen.queryByTestId("horse-profile-edit-save")).toBeNull();
  expect(api.patch).toHaveBeenCalledTimes(1);
});

test("Save Mine sends what was typed again, checked against their value, as a new request", async () => {
  api.patch.mockImplementationOnce(() => answer(409, CONFLICT))
    .mockImplementationOnce(() => Promise.resolve({ data: { ...HORSE, discipline: "Jumper" } }));
  mount();
  await screen.findByTestId("horse-profile-edit-name");
  type("Discipline", "Jumper");
  save();
  fireEvent.click(await screen.findByTestId("horse-profile-save-mine"));
  await screen.findByTestId("horse-profile-edit-saved");
  const { request_id: requestId, ...body } = sentBody(1);
  expect(body).toEqual({ discipline: "Jumper", base: { discipline: "Dressage" } });
  expect(requestId).not.toBe(sentBody(0).request_id);
});

test("Use Theirs puts their value in the field and sends nothing", async () => {
  api.patch.mockImplementationOnce(() => answer(409, CONFLICT));
  mount();
  await screen.findByTestId("horse-profile-edit-name");
  type("Discipline", "Jumper");
  type("Training goals", "Leg yield");
  save();
  fireEvent.click(await screen.findByTestId("horse-profile-use-theirs"));
  expect(field("Discipline")).toHaveValue("Dressage");
  expect(field("Training goals")).toHaveValue("Leg yield");
  expect(screen.queryByTestId("horse-profile-conflict")).toBeNull();
  expect(api.patch).toHaveBeenCalledTimes(1);
  // What is left to save is the other change, against the value now shown for discipline.
  api.patch.mockImplementationOnce(() => Promise.resolve({ data: { ...HORSE, discipline: "Dressage", training_goals: "Leg yield" } }));
  save();
  await screen.findByTestId("horse-profile-edit-saved");
  const { request_id: requestId, ...body } = sentBody(1);
  expect(body).toEqual({ training_goals: "Leg yield", base: { training_goals: "Flying changes" } });
  expect(requestId).toMatch(REQUEST_ID);
});

test("a refusal reads as a refusal: a horse on stall rest keeps its status, and the next save is a new request", async () => {
  mockUser = { id: "m-1", role: "barn_manager", barn_id: "barn-a" };
  const STALL_REST = "This horse is on stall rest. End stall rest from its stall-rest panel (barn management or a trainer who manages stall rest) to change its status.";
  api.patch.mockImplementationOnce(() => answer(409, { code: "stall_rest_active", end_route: "/api/horses/h-1/stall-rest/end", message: STALL_REST }))
    .mockImplementationOnce(() => Promise.resolve({ data: { ...HORSE, status: "rehab" } }));
  mount();
  await screen.findByTestId("horse-profile-edit-name");
  type("Status", "rehab");
  save();
  expect(await screen.findByTestId("horse-profile-edit-error")).toHaveTextContent(STALL_REST);
  expect(screen.queryByTestId("horse-profile-conflict")).toBeNull();
  expect(field("Status")).toHaveValue("rehab");
  save();
  await screen.findByTestId("horse-profile-edit-saved");
  expect(sentBody(0)).toMatchObject({ status: "rehab", base: { status: "active" } });
  expect(sentBody(1).request_id).not.toBe(sentBody(0).request_id);
});

test("barn management also edits status and wellness score; a trainer and an owner don't", async () => {
  for (const role of ["trainer", "horse_owner", "parent"]) {
    mockUser = { id: "u-1", role, barn_id: "barn-a" };
    const { unmount } = mount();
    await screen.findByTestId("horse-profile-edit-name");
    expect(screen.queryByLabelText("Status")).toBeNull();
    expect(screen.queryByLabelText("Wellness score")).toBeNull();
    unmount();
  }
  mockUser = { id: "m-1", role: "barn_owner", barn_id: "barn-a" };
  api.patch.mockImplementationOnce((url, body) => Promise.resolve({ data: { ...HORSE, wellness_score: body.wellness_score } }));
  mount();
  await screen.findByTestId("horse-profile-edit-name");
  expect(field("Status")).toHaveValue("active");
  type("Wellness score", "9");
  save();
  await screen.findByTestId("horse-profile-edit-saved");
  expect(sentBody(0)).toMatchObject({ wellness_score: 9, base: { wellness_score: 8 } });
});

test("a wellness score that isn't a whole number is not sent", async () => {
  mockUser = { id: "m-1", role: "barn_manager", barn_id: "barn-a" };
  mount();
  await screen.findByTestId("horse-profile-edit-name");
  type("Wellness score", "8.5");
  save();
  expect(await screen.findByTestId("horse-profile-edit-error")).toHaveTextContent("Enter the wellness score as a whole number.");
  expect(api.patch).not.toHaveBeenCalled();
});

test("a merged profile, or one the server says this person can't edit, offers no form", async () => {
  api.get.mockImplementation(() => Promise.resolve({ data: { ...HORSE, lifecycle_state: "merged" } }));
  const { unmount } = mount();
  expect(await screen.findByTestId("horse-profile-edit-blocked")).toHaveTextContent("This profile was merged into another horse. Edit that horse instead.");
  expect(screen.queryByTestId("horse-profile-edit-save")).toBeNull();
  unmount();
  api.get.mockImplementation(() => Promise.resolve({ data: { ...HORSE, photo: { can_edit: false } } }));
  mount();
  expect(await screen.findByTestId("horse-profile-edit-blocked")).toHaveTextContent("You can't edit this horse's profile.");
  expect(screen.queryByTestId("horse-profile-edit-save")).toBeNull();
});

test("a horse that isn't theirs says so; a failed read says it couldn't be loaded, and Try Again reads again", async () => {
  api.get.mockImplementation(() => answer(404, "Horse not found"));
  const { unmount } = mount();
  expect(await screen.findByText("This horse isn't available to you.")).toBeInTheDocument();
  unmount();
  api.get.mockReset();
  api.get.mockImplementationOnce(() => answer(500, "boom")).mockImplementationOnce(() => Promise.resolve({ data: HORSE }));
  mount();
  expect(await screen.findByText("This horse couldn't be loaded.")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("horse-profile-edit-retry"));
  expect(await screen.findByTestId("horse-profile-edit-name")).toHaveTextContent("Bella");
  expect(api.get).toHaveBeenCalledTimes(2);
});

test("the horse page offers the editor by the server's answer where it has one, else by role, never for a merged profile", () => {
  const trainer = { role: "trainer" }, groom = { role: "groom" }, manager = { role: "barn_manager" };
  expect(offersProfileEdit(trainer, { id: "h-1" })).toBe(true);
  expect(offersProfileEdit(manager, { id: "h-1" })).toBe(true);
  expect(offersProfileEdit(groom, { id: "h-1" })).toBe(false);
  expect(offersProfileEdit(trainer, { id: "h-1", photo: { can_edit: false } })).toBe(false);
  expect(offersProfileEdit(groom, { id: "h-1", photo: { can_edit: true } })).toBe(true);
  expect(offersProfileEdit(manager, { id: "h-1", lifecycle_state: "merged", photo: { can_edit: true } })).toBe(false);
  expect(offersProfileEdit(manager, null)).toBe(false);
});

test("Back goes to the owner page for the owner side, else to the horse page, when nothing was recorded", async () => {
  for (const [role, home] of [["horse_owner", "/owner/horses/h-1"], ["parent", "/owner/horses/h-1"], ["rider", "/owner/horses/h-1"],
    ["trainer", "/horses/h-1"], ["barn_manager", "/horses/h-1"]]) {
    mockUser = { id: "u-1", role, barn_id: "barn-a" };
    const { unmount } = mount();
    await screen.findByTestId("horse-profile-edit-name");
    expect(screen.getByTestId("stub-back")).toHaveTextContent(home);
    unmount();
  }
});

test("the page reads Edit Profile, with the horse's name under it", async () => {
  mount();
  expect(await screen.findByRole("heading", { level: 1 })).toHaveTextContent(/^Edit Profile$/);
  expect(screen.getByTestId("horse-profile-edit-name")).not.toBeEmptyDOMElement();
});
