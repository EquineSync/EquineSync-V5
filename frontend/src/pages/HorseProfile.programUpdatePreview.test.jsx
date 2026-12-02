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
  audience: [{ user_id: "owner-id", name: "Chris" }], cadence: "weekly", will_send_notice: false,
  in_app_audience: { owners: [{ user_id: "owner-id", name: "Chris" }], wards: [], reader_count: 1 } };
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

const familyPath = "/horses/juniper/training-updates";
const publishPath = "/training-work/tpw_a/owner-update";
const effectivePreview = {
  ...shown, in_app_audience: { owners: shown.audience, wards: [], reader_count: 1 },
};
const publication = {
  id: "tou_shared", work_id: work.id, horse_id: horse.id, text: shown.text, date: day, cadence: "weekly",
  preview_version: shown.preview_version, revision: 1, published_at: "2026-10-10T12:00:00Z",
  audience_user_ids: ["owner-id"], published_by_user_id: "viewer", corrected: false, changed_since_shared: false,
  delivery: { state: "published", visible_in_app: true, notice: "not_sent" },
};

test("R006 an independently owning staff reader sees the published family copy on HorseProfile Training", async () => {
  const otherReads = api.get.getMockImplementation();
  api.get.mockImplementation((url, config) => {
    if (url !== familyPath) return otherReads(url, config);
    return Promise.resolve({ data: { horse_id: horse.id, items: config?.params?.view === "family"
      ? [{ id: "family-rev", horse_id: horse.id, work_id: work.id, text: "Family revision.", revision: 1,
        date: day, delivery: { state: "published", visible_in_app: true, notice: "not_sent" } }]
      : [{ ...publication, text: "Previous recipient's revision." }] } });
  });
  page("barn_owner");
  await screen.findByText("No records yet.");
  await waitFor(() => expect(screen.queryByText("Family revision.")).not.toBeNull());
  expect(screen.queryByText("Previous recipient's revision.")).toBeNull();
  expect(screen.queryByRole("button", { name: /publish|preview update for session/i })).toBeNull();
});

test("R006 a changed preview requires a fresh deliberate publish even when the accepted words are identical", async () => {
  const newOwners = [{ user_id: "new-owner", name: "Dara" }];
  const fresh = { ...effectivePreview, preview_version: "changed-audience-digest", audience: newOwners,
    in_app_audience: { owners: newOwners, wards: [], reader_count: 1 } };
  preview.mockResolvedValueOnce({ data: effectivePreview }).mockResolvedValue({ data: fresh });
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: {
    code: "preview_changed", message: "Preview it again.", current: fresh,
  } } } }).mockResolvedValue({ data: { ...publication, preview_version: fresh.preview_version, audience_user_ids: ["new-owner"] } });
  page();
  fireEvent.click(await viewButton());
  expect(await screen.findByText(shown.text)).toBeVisible();
  const publishButton = () => screen.queryByRole("button", { name: /publish.*update/i });
  expect(publishButton()).not.toBeNull();
  await act(async () => { fireEvent.click(publishButton()); });
  // The conflict may supply the new preview itself or ask the operator to reopen it.
  if (!screen.queryByText("Dara")) fireEvent.click(await viewButton());
  expect(await screen.findByText("Dara")).toBeVisible();
  await waitFor(() => expect(publishButton()).toBeEnabled());
  expect(api.post).toHaveBeenCalledTimes(1);
  fireEvent.click(publishButton());
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  const [first, second] = api.post.mock.calls;
  expect(first[0]).toBe(publishPath);
  expect(first[1]).toEqual({ request_id: expect.any(String), preview_version: shown.preview_version });
  expect(second[0]).toBe(publishPath);
  expect(second[1]).toEqual({ request_id: expect.any(String), preview_version: fresh.preview_version });
  expect(second[1].request_id).not.toBe(first[1].request_id);
});

test("R006 preview explains guardian counts for each addressed minor and counts each eligible reader once", async () => {
  // Chris owns and stands for both. A second guardian stands for Sam. Neither minor may read this publisher.
  const tia = { user_id: "kid_1", name: "Tia Lee" };
  const sam = { user_id: "kid_2", name: "Sam Lee" };
  preview.mockResolvedValue({ data: { ...shown, audience: [...shown.audience, tia, sam],
    in_app_audience: { owners: shown.audience, wards: [{ ...tia, guardian_count: 1 }, { ...sam, guardian_count: 2 }],
      reader_count: 2 } } });
  page("barn_manager");
  fireEvent.click(await viewButton());
  const panel = await screen.findByRole("region", { name: "Selected update preview" });
  await within(panel).findByText(shown.text);
  expect(panel).toHaveTextContent(shown.text);
  expect(panel).toHaveTextContent(/Tia Lee[’']s eligible guardians\s*:\s*1\b/i);
  expect(panel).toHaveTextContent(/Sam Lee[’']s eligible guardians\s*:\s*2\b/i);
  expect(panel).toHaveTextContent(/eligible readers\s*:\s*2\b|\b2 eligible readers/i);
  const eligibleOwners = within(panel).getByRole("list", { name: /eligible owners/i });
  expect(within(eligibleOwners).getByText("Chris")).toBeVisible();
  expect(eligibleOwners).not.toHaveTextContent(/Tia|Sam/i);
  expect(panel).not.toHaveTextContent(/delivered|queued|owner-id|kid_[12]|Private notes/i);
  expect(api.post).not.toHaveBeenCalled();
});

test("R006 a pending publication cannot carry its receipt into a different active role", async () => {
  let settle;
  preview.mockResolvedValue({ data: effectivePreview });
  api.post.mockImplementation(() => new Promise(resolve => { settle = resolve; }));
  const view = page();
  fireEvent.click(await viewButton());
  await screen.findByText(shown.text);
  const publish = screen.queryByRole("button", { name: /publish.*update/i });
  expect(publish).not.toBeNull();
  fireEvent.click(publish);
  expect(api.post).toHaveBeenCalledTimes(1);
  mockPerson = { ...mockPerson, role: "groom" };
  view.rerender(<MemoryRouter initialEntries={["/horses/juniper?tab=training"]}>
    <Routes><Route path="/horses/:id" element={<HorseProfile />} /></Routes></MemoryRouter>);
  await screen.findByText("No records yet.");
  await act(async () => settle({ data: publication }));
  expect(screen.queryByText(shown.text)).toBeNull();
  expect(screen.queryByText(/\bpublished\b/i)).toBeNull();
  expect(screen.queryByRole("button", { name: /publish.*update/i })).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("R006 an unconfirmed publish retries the exact scoped action and focuses the verified receipt", async () => {
  let fail;
  api.post.mockImplementationOnce(() => new Promise((_resolve, reject) => { fail = reject; }))
    .mockResolvedValueOnce({ data: publication });
  page();
  fireEvent.click(await viewButton());
  await screen.findByText(shown.text);
  expect(api.post).not.toHaveBeenCalled();
  const button = screen.queryByRole("button", { name: "Publish update" });
  expect(button).toBeEnabled();
  fireEvent.click(button);
  fireEvent.click(button);
  expect(api.post).toHaveBeenCalledTimes(1);
  await act(async () => fail(denied(503)));
  const retry = await screen.findByRole("button", { name: "Retry publication" });
  fireEvent.click(retry);
  expect(await screen.findByText("Update published in EquineSync.")).toHaveFocus();
  const [first, second] = api.post.mock.calls;
  expect(first).toEqual([publishPath, { request_id: expect.any(String), preview_version: shown.preview_version },
    expect.objectContaining({ _expectedUser: "viewer", _expectedBarn: "barn" })]);
  expect(second).toEqual(first);
  expect(api.post).toHaveBeenCalledTimes(2);
});

test.each(["work_id", "preview_version", "text"])(
  "R006 a publish response with a different %s cannot confirm the selected preview", async field => {
    api.post.mockResolvedValue({ data: { ...publication, [field]: "another-value" } });
    page();
    fireEvent.click(await viewButton());
    await screen.findByText(shown.text);
    const button = screen.queryByRole("button", { name: "Publish update" });
    expect(button).toBeEnabled();
    fireEvent.click(button);
    expect(await screen.findByRole("button", { name: "Retry publication" })).toBeVisible();
    expect(screen.queryByText("Update published in EquineSync.")).toBeNull();
  });

test("R006 a terminal publish 401 clears the work controls and accepted preview", async () => {
  api.post.mockRejectedValueOnce(denied(401));
  page();
  fireEvent.click(await viewButton());
  await screen.findByText(shown.text);
  const button = screen.queryByRole("button", { name: "Publish update" });
  expect(button).toBeEnabled();
  fireEvent.click(button);
  expect(await screen.findByRole("link", { name: "Sign in again" })).toBeVisible();
  expect(screen.queryByText(shown.text)).toBeNull();
  expect(screen.queryByLabelText("Session date")).toBeNull();
});
