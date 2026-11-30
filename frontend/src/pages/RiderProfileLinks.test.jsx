import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import RiderProfileLinks from "./RiderProfileLinks";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), put: jest.fn() }, activeBarn: { get: () => "orchard" },
  fmtDateTime: value => value, BASE_URL: "",
}));

const path = "/rider-profile-links";
const rider = { id: "local", name: "Riley", profile: null, version: 0, last_change: null };
const profile = { id: "child-a", name: "Avery Student" };
const page = items => ({ data: { items, next_after: null } });
const actor = role => useAuth.mockReturnValue({ user: { id: role, role, barn_id: "orchard" } });
const app = (route = "/rider-profile-links?rider=local") => <MemoryRouter initialEntries={[route]}><RiderProfileLinks /></MemoryRouter>;

beforeEach(() => { jest.resetAllMocks(); actor("barn_manager"); });

test("trainer reads the link and its missing provenance without querying students or financial data", async () => {
  actor("trainer");
  api.get.mockResolvedValue(page([{ ...rider, profile }]));
  render(app());
  expect(await screen.findByText("Avery Student")).toBeInTheDocument();
  expect(screen.getByText("Link maker and time: Not recorded")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Edit link" })).toBeNull();
  expect(api.get.mock.calls.map(([route]) => route)).toEqual([path]);
  expect(api.get.mock.calls[0][1].params).toEqual({ rider_id: "local" });
});

test("manager retries an uncertain save with the identical action and sees the confirmed provenance", async () => {
  let saved = false;
  api.get.mockImplementation(async route => route === path + "/students" ? page([profile]) :
    page([saved ? { ...rider, profile, version: 1, last_change: { by: "Mae Manager", at: "2026-11-30", action: "set" } } : rider]));
  api.put.mockRejectedValueOnce(new Error("Confirmation unavailable")).mockImplementationOnce(async () => { saved = true; });
  render(app());
  fireEvent.click(await screen.findByRole("button", { name: "Link student profile" }));
  await screen.findByRole("option", { name: /^Avery Student/ });
  fireEvent.change(screen.getByRole("combobox"), { target: { value: profile.id } });
  fireEvent.click(screen.getByRole("button", { name: "Save link" }));
  fireEvent.click(await screen.findByRole("button", { name: "Retry same change" }));
  expect(await screen.findByText(/Linked by Mae Manager/)).toBeInTheDocument();
  expect(api.put).toHaveBeenCalledTimes(2);
  expect(api.put.mock.calls[1]).toEqual(api.put.mock.calls[0]);
  expect(api.put.mock.calls[0][1]).toEqual({ student_profile_id: profile.id, expected_version: 0, request_id: expect.any(String) });
});

test("a stale removal reads the new link and requires a fresh confirmation", async () => {
  let changed = false;
  api.get.mockImplementation(async route => route.endsWith("/students") ? page([profile]) :
    page([{ ...rider, profile: changed ? { id: "other", name: "Blair Student" } : profile, version: changed ? 2 : 1 }]));
  api.put.mockImplementationOnce(async () => { changed = true; throw Object.assign(new Error("Stale"), { response: { status: 409 } }); });
  render(app());
  fireEvent.click(await screen.findByRole("button", { name: "Edit link" }));
  await waitFor(() => expect(screen.queryByText("Reading student profiles…")).toBeNull());
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "" } });
  fireEvent.click(screen.getByRole("button", { name: "Remove link" }));
  expect(await screen.findByText("Blair Student")).toBeInTheDocument();
  expect(screen.queryByRole("combobox")).toBeNull();
  expect(api.put.mock.calls.map(([, body]) => body)).toEqual([
    { student_profile_id: null, expected_version: 1, request_id: expect.any(String) }]);
});

test("changing identity clears an open chooser and cannot restore its delayed student names", async () => {
  let finish;
  api.get.mockImplementation(route => route.endsWith("/students") ? new Promise(resolve => { finish = resolve; }) : Promise.resolve(page([rider])));
  const view = render(app());
  fireEvent.click(await screen.findByRole("button", { name: "Link student profile" }));
  actor("parent");
  view.rerender(app());
  await act(async () => finish(page([profile])));
  expect(screen.queryByText("Avery Student")).toBeNull();
  expect(screen.queryByText("Riley")).toBeNull();
  expect(api.put).not.toHaveBeenCalled();
});

test("same-name riders and profiles keep their record references across chooser pages, save and reload", async () => {
  const other = { ...rider, id: "local-2", name: "Casey" };
  const first = { ...rider, name: "Casey" };
  const a = { id: "child-a", name: "Alex" }, b = { id: "child-b", name: "Alex" };
  let linked = false;
  api.get.mockImplementation(async (route, config) => {
    if (route.endsWith("/students")) return config.params.after ? page([b]) :
      { data: { items: [a], next_after: "child-a" } };
    return page([first, linked ? { ...other, profile: b, version: 1 } : other]);
  });
  api.put.mockImplementation(async () => { linked = true; });
  const { unmount } = render(app(path));
  await screen.findAllByRole("button", { name: "Link student profile" });
  const chosen = screen.queryByRole("region", { name: "Casey · Rider reference local-2" });
  expect(chosen).not.toBeNull();
  fireEvent.click(within(chosen).getByRole("button", { name: "Link student profile" }));
  await screen.findByRole("option", { name: "Alex · Student reference child-a" });
  fireEvent.click(screen.getByRole("button", { name: "More profiles" }));
  await screen.findByRole("option", { name: "Alex · Student reference child-b" });
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "child-b" } });
  fireEvent.click(screen.getByRole("button", { name: "Save link" }));
  await screen.findByText("Profile link saved.");
  expect(api.put.mock.calls.map(([route, body]) => [route, body.student_profile_id])).toEqual([[path + "/local-2", "child-b"]]);
  unmount();
  render(app(path));
  const selected = await screen.findByRole("region", { name: "Casey · Rider reference local-2" });
  expect(within(selected).getByText("Student reference child-b")).toBeInTheDocument();
  expect(within(screen.getByRole("region", { name: "Casey · Rider reference local" })).getByText("No profile linked")).toBeInTheDocument();
});

test("an unavailable legacy link needs an explicit removal confirmation", async () => {
  api.get.mockImplementation(async route => route.endsWith("/students") ? page([]) :
    page([{ ...rider, profile: { id: null, name: "Profile unavailable" } }]));
  render(app());
  fireEvent.click(await screen.findByRole("button", { name: "Edit link" }));
  await waitFor(() => expect(screen.queryByText("Reading student profiles…")).toBeNull());
  const removal = screen.getByRole("button", { name: "Remove link" });
  expect(removal.disabled).toBe(true);
  fireEvent.click(screen.getByRole("checkbox", { name: "Remove the existing unavailable profile link" }));
  expect(removal.disabled).toBe(false);
  fireEvent.click(removal);
  expect(api.put.mock.calls[0][1].student_profile_id).toBeNull();
});

test.each([401, 403])("later rider-page refusal %s hides previously loaded riders", async status => {
  api.get.mockResolvedValueOnce({ data: { items: [rider], next_after: "local" } })
    .mockRejectedValueOnce({ response: { status } });
  render(app(path));
  fireEvent.click(await screen.findByRole("button", { name: "More rider records" }));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  await act(async () => {});
  expect(screen.queryByText("Riley")).toBeNull();
  expect(screen.queryByRole("button", { name: "More rider records" })).toBeNull();
});

test("later chooser refusal removes the loaded student names and draft controls", async () => {
  api.get.mockResolvedValueOnce(page([rider]))
    .mockResolvedValueOnce({ data: { items: [profile], next_after: "child-a" } })
    .mockRejectedValueOnce({ response: { status: 403 } });
  render(app());
  fireEvent.click(await screen.findByRole("button", { name: "Link student profile" }));
  await screen.findByRole("option", { name: /^Avery Student/ });
  fireEvent.change(screen.getByRole("combobox"), { target: { value: profile.id } });
  expect(screen.getByRole("button", { name: "Save link" }).disabled).toBe(false);
  fireEvent.click(await screen.findByRole("button", { name: "More profiles" }));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(3));
  await act(async () => {});
  expect(screen.queryByRole("option", { name: /^Avery Student/ })).toBeNull();
  expect(screen.queryByRole("combobox")).toBeNull();
  expect(screen.queryByRole("button", { name: "Save link" })).toBeNull();
  expect(api.put).not.toHaveBeenCalled();
});
