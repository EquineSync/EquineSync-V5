import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import HorseProfile from "./HorseProfile";
import { api } from "../lib/api";

let mockPerson;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockPerson }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => "barn" } }));
const day = "2026-10-10";
const horse = { id: "juniper", name: "Juniper", status: "active" };
const work = { id: "tpw_a", horse_id: horse.id, date: day, state: "completed", slot: 2, completion: { notes: "Private notes", brief_update: { state: "accepted" } } };
const shown = { work_id: work.id, text: "Worked on transitions.", preview_version: "server-digest", date: day,
  audience: [{ user_id: "owner-id", name: "Chris" }], cadence: "weekly", will_send_notice: false };
const settled = (...items) => ({ data: { date: day, settled_for_this_day: items, truncated: false } });
const denied = status => ({ response: { status, data: { detail: "Private reason" } } });
let queue, preview;
beforeEach(() => {
  queue = jest.fn().mockResolvedValue(settled(work)); preview = jest.fn().mockResolvedValue({ data: shown });
  api.post.mockReset(); api.get.mockReset().mockImplementation((url, config) => {
    if (url === "/horses/juniper") return Promise.resolve({ data: horse });
    if (url === "/training/loggable-horses") return Promise.resolve({ data: { date: day, restricted: false, horse_ids: null } });
    if (url === "/training-work/queue") return queue(config.params.date);
    if (url === "/training-work/tpw_a/owner-update/preview") return preview();
    if (url.endsWith("horse_id=juniper")) return Promise.resolve({ data: [] });
    return Promise.reject(denied(404));
  });
});
const page = (role = "trainer") => {
  mockPerson = { id: "viewer", role, barn_id: "barn" };
  return render(<MemoryRouter initialEntries={["/horses/juniper?tab=training"]}>
    <Routes><Route path="/horses/:id" element={<HorseProfile />} /></Routes></MemoryRouter>);
};
const viewButton = () => screen.findByRole("button", { name: /preview update for session 2/i });

test("R006 opens an accepted completion from the horse's Training tab and previews the exact text and listed owners", async () => {
  page();
  const button = await viewButton();
  expect(queue).toHaveBeenCalledWith(day);
  expect(preview).not.toHaveBeenCalled();
  fireEvent.click(button);
  expect(await screen.findByText(shown.text)).toBeInTheDocument();
  expect(screen.getByText("Owners listed in this preview")).toBeInTheDocument();
  expect(screen.getByText("Chris")).toBeInTheDocument();
  expect(screen.queryByText("Private notes")).toBeNull();
  expect(screen.queryByText("owner-id")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});
test("R006 only the chosen horse's accepted, unpublished, current session can offer a preview", async () => {
  queue.mockResolvedValue(settled({ ...work, horse_id: "other" }, { ...work, slot: 3, completion: { brief_update: { state: "declined" } } },
    { ...work, completion: { brief_update: { state: "accepted", stale: true } } }, { ...work, completion: { brief_update: { state: "accepted", published: true } } }));
  page();
  expect(await screen.findByText("No updates are ready to preview for this horse on this day.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /preview update for session/i })).toBeNull();
});
test("R006 truncation never verifies that no eligible work exists", async () => {
  queue.mockResolvedValue({ data: { date: day, truncated: true, settled_for_this_day: [] } });
  page("barn_manager");
  expect(await screen.findByText(/only part of the work queue/i)).toBeInTheDocument();
  expect(screen.queryByText(/no updates are ready/i)).toBeNull();
});
test("programs switched off on the server offers no staff date or preview control", async () => {
  let decline;
  queue.mockImplementation(() => new Promise((_resolve, reject) => { decline = reject; }));
  page();
  await waitFor(() => expect(queue).toHaveBeenCalledTimes(1));
  await act(async () => decline({ response: { status: 404, data: { detail: "Not found" } } }));
  expect(screen.queryByRole("region", { name: "Owner update previews" })).toBeNull();
  expect(screen.queryByLabelText("Session date")).toBeNull();
});
test.each(["groom", "barn_owner"])("the program actor contract offers a %s no staff work entry", async role => {
  page(role);
  await screen.findByText("No records yet.");
  expect(api.get.mock.calls.map(([url]) => url)).not.toContain("/training/loggable-horses");
  expect(screen.queryByLabelText("Session date")).toBeNull();
});
test("an older day's slow preview cannot appear after the trainer changes the day", async () => {
  let finish;
  preview.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  queue.mockImplementation(date => Promise.resolve({ data: { date, truncated: false, settled_for_this_day: date === day ? [work] : [] } }));
  page();
  fireEvent.click(await viewButton());
  expect(await screen.findByText("Loading the preview…")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Session date"), { target: { value: "2026-10-09" } });
  expect(await screen.findByText("No updates are ready to preview for this horse on this day.")).toBeInTheDocument();
  await act(async () => finish({ data: shown }));
  expect(screen.queryByText(shown.text)).toBeNull();
});
test.each([401,403,404,503])("a preview %i clears private content and offers the appropriate next step", async status => {
  preview.mockResolvedValueOnce({ data: shown }).mockRejectedValueOnce(denied(status));
  page();
  fireEvent.click(await viewButton());
  expect(await screen.findByText(shown.text)).toBeInTheDocument();
  fireEvent.click(await viewButton());
  await waitFor(() => expect(screen.queryByText(shown.text)).toBeNull());
  if (status === 401) {
    expect(await screen.findByRole("link", { name: "Sign in again" })).toBeInTheDocument();
    expect(screen.queryByLabelText("Session date")).toBeNull();
  } else if (status === 503) {
    const failure = await screen.findByText("The preview could not be loaded.");
    fireEvent.click(within(failure.parentElement).getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(shown.text)).toBeInTheDocument();
  } else expect(await screen.findByText("This preview is unavailable.")).toBeInTheDocument();
  expect(screen.queryByText("Private reason")).toBeNull();
});
test("a stale brief, a changed session, or a malformed preview cannot be shown as confirmed", async () => {
  preview.mockResolvedValue({ data: { ...shown, work_id: "other", audience: [] } });
  page();
  fireEvent.click(await viewButton());
  expect(await screen.findByText("The preview could not be loaded.")).toBeInTheDocument();
  expect(screen.queryByText(shown.text)).toBeNull();
});
