import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import RiderProfiles from "./RiderProfiles";
import Sidebar from "../components/Sidebar";
import { api } from "../lib/api";
import { resetRiderPracticeAvailable } from "../lib/riderPracticeCapability";

let mockReader;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockReader }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
jest.mock("../components/ProfileMenu", () => () => null);
jest.mock("../components/Logo", () => ({ Logo: () => null }));
const route = "/rider-profiles/r1";
const page = () => <MemoryRouter initialEntries={[route]}><Routes>
  <Route path="/rider-profiles/:riderId" element={<RiderProfiles />} />
</Routes></MemoryRouter>;
beforeEach(() => { jest.clearAllMocks(); resetRiderPracticeAvailable(); mockReader = { id: "one", barn_id: "barn-a", role: "groom" }; });

test.each([
  ["groom", true, false], ["working_student", true, false], ["veterinarian", true, false],
  ["trainer", false, false], ["trainer", true, true], ["admin", true, true],
  ["barn_manager", true, true], ["barn_owner", true, true],
])(
  "FF-16-R001 real sidebar offers the staff directory for %s with switch %s only when permitted", async (role, available, offered) => {
    mockReader.role = role;
    api.get.mockImplementation(async url => ({ data: url === "/practice/available" ? { available } : [] }));
    render(<MemoryRouter initialEntries={["/rider-profiles"]}><Sidebar /></MemoryRouter>);
    if (["trainer", "admin", "barn_manager", "barn_owner"].includes(role)) await waitFor(() => expect(api.get).toHaveBeenCalledWith("/practice/available"));
    await act(async () => {});
    for (const button of screen.queryAllByRole("button", { expanded: false })) fireEvent.click(button);
    const link = screen.queryByRole("link", { name: "Rider profiles" });
    if (offered) expect(link?.getAttribute("href")).toBe("/rider-profiles");
    else expect(link).not.toBeInTheDocument();
  });

test("FF-16-R001 the same rider URL cannot retain an answer after the signed-in family changes", async () => {
  mockReader.role = "parent";
  let finish;
  let attempts = 0;
  api.get.mockImplementation(() => ++attempts === 1 ? new Promise(resolve => { finish = resolve; })
    : Promise.reject({ response: { status: 403 } }));
  const view = render(page());
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  mockReader = { ...mockReader, id: "two" };
  view.rerender(page());
  await waitFor(() => expect(screen.queryByText(/profile is unavailable/i)).not.toBeNull());
  await act(async () => finish({ data: { rider: { id: "r1", full_name: "Previous family" }, relationship: "guardian", horses: [], lessons: { recent: 0, recent_days: 90, upcoming: 0 } } }));
  expect(screen.queryByText("Previous family")).not.toBeInTheDocument();
  expect(api.get.mock.calls.map(([url]) => url)).not.toContain("/riders/r1/history");
});

test("FF-16-R001 a platform administrator outside a barn has no rider entry or profile read", async () => {
  mockReader = { id: "platform", role: "admin", platform_role: "super_admin" };
  api.get.mockResolvedValue({ data: { available: true } });
  render(<MemoryRouter><Sidebar /><RiderProfiles /></MemoryRouter>);
  await act(async () => {});
  expect(screen.queryByRole("link", { name: "Rider profiles" })).toBeNull();
  expect(api.get.mock.calls.some(([url]) => url === "/riders" || url === "/practice/available")).toBe(false);
});

test("FF-16-R001 a 401 from the previous account cannot lock the new account on the same rider URL", async () => {
  mockReader.role = "parent";
  let rejectOld;
  const fresh = { rider: { id: "r1", full_name: "Current rider" }, relationship: "guardian", horses: [],
    lessons: { recent: 0, recent_days: 90, upcoming: 0 } };
  api.get.mockImplementation(async () => new Promise((_resolve, reject) => { rejectOld = reject; }));
  const view = render(page());
  await waitFor(() => expect(rejectOld).toBeDefined());
  mockReader = { ...mockReader, id: "two" };
  api.get.mockImplementation(async url => ({ data: url.endsWith("/profile") ? fresh : { rider_id: "r1", pieces: [], gaps: [] } }));
  view.rerender(page());
  await screen.findByRole("heading", { name: "Current rider" });
  await act(async () => rejectOld({ response: { status: 401 } }));
  expect(screen.queryByRole("link", { name: "Sign in again" })).not.toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Current rider" })).toBeInTheDocument();
});
