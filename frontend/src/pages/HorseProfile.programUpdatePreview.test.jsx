import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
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
function scopedOptions(id, date, rows, truncated = false) {
  return { data: { horse_id: id, date, truncated,
    items: rows.map(({ id, enrollment_id, date, slot }) => ({ id, enrollment_id, date, slot })) } };
}
let queue, preview, eligible;
beforeEach(() => {
  eligible = date => date === day ? [firstWork] : [];
  queue = jest.fn().mockResolvedValue(settled(work)); preview = jest.fn().mockResolvedValue({ data: shown });
  api.post.mockReset(); api.get.mockReset().mockImplementation((url, config) => {
    if (url === "/horses/juniper") return Promise.resolve({ data: horse });
    if (url === "/training-work/queue") return queue(config.params.date);
    if (url === optionsPath) {
      const date = config.params?.date ?? day;
      return queue(date).then(({ data }) => scopedOptions(horse.id, date, eligible(date), data.truncated));
    }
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
  expect(screen.getByText("Who Can Read")).toBeInTheDocument();
  expect(screen.getByText("Chris")).toBeInTheDocument();
  expect(screen.queryByText("Private notes")).toBeNull();
  expect(screen.queryByText("owner-id")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});
test("R009 the preview shows the training goals that will be published with the text", async () => {
  preview.mockResolvedValue({ data: { ...shown, goals: ["Lengthen stride"] } });
  page();
  fireEvent.click(await viewButton());
  expect(await screen.findByText("Training goals shown with it: Lengthen stride")).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith("/training-work/tpw_a/owner-update/preview",
    expect.objectContaining({ params: expect.objectContaining({ goals: "shown" }) }));
});
test("R009 a preview without training goals shows no goal line", async () => {
  page();
  fireEvent.click(await viewButton());
  expect(await screen.findByText(shown.text)).toBeInTheDocument();
  expect(screen.queryByText(/Training goals/)).toBeNull();
});
test("R006 only the chosen horse's accepted, unpublished, current session can offer a preview", async () => {
  eligible = () => [];
  queue.mockResolvedValue(settled({ ...work, horse_id: "other" }, { ...work, slot: 3, completion: { brief_update: { state: "declined" } } },
    { ...work, completion: { brief_update: { state: "accepted", stale: true } } }, { ...work, completion: { brief_update: { state: "accepted", published: true } } }));
  page();
  expect(await screen.findByText("No updates are ready to preview for this horse on this day.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /preview update for session/i })).toBeNull();
});
test("R006 truncation never verifies that no eligible work exists", async () => {
  eligible = () => [];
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
  expect(screen.queryByRole("region", { name: "Owner Update Previews" })).toBeNull();
  expect(screen.queryByLabelText("Session date")).toBeNull();
});
test.each(["groom", "barn_owner"])("the program actor contract offers a %s no staff work entry", async role => {
  page(role);
  await screen.findByText("No records yet.");
  expect(api.get.mock.calls.map(([url]) => url)).not.toContain("/training/loggable-horses");
  expect(api.get.mock.calls.map(([url]) => url)).not.toContain(optionsPath);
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
  expect(first[1]).toEqual({ request_id: expect.any(String), preview_version: shown.preview_version, goals_shown: true });
  expect(second[0]).toBe(publishPath);
  expect(second[1]).toEqual({ request_id: expect.any(String), preview_version: fresh.preview_version, goals_shown: true });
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
  const guardians = within(panel).getByRole("list", { name: "Eligible guardians by child" });
  expect(within(guardians).getAllByRole("listitem")).toHaveLength(2);
  expect(within(guardians).getByText("Tia Lee’s eligible guardians: 1", { selector: "li" })).toBeVisible();
  expect(within(guardians).getByText("Sam Lee’s eligible guardians: 2", { selector: "li" })).toBeVisible();
  expect(within(panel).getByText("Eligible readers: 2", { selector: "p" })).toBeVisible();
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
  let confirmed = false;
  readySessions(() => confirmed ? [] : [firstWork], false, () => confirmed ? [sharedWork(firstWork)] : []);
  api.post.mockImplementationOnce(() => new Promise((_resolve, reject) => { fail = reject; }))
    .mockImplementationOnce(async () => { confirmed = true; return { data: publication }; });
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
  expect(first).toEqual([publishPath, { request_id: expect.any(String), preview_version: shown.preview_version, goals_shown: true },
    expect.objectContaining({ _expectedUser: "viewer", _expectedBarn: "barn" })]);
  expect(second).toEqual(first);
  expect(api.post).toHaveBeenCalledTimes(2);
  await waitFor(() => expect(screen.queryByRole("button", { name: /preview update for session 2/i })).toBeNull());
  expect(screen.getByText("Update published in EquineSync.")).toBeVisible();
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

const optionsPath = "/horses/juniper/training-update-options";
const firstWork = { ...work, enrollment_id: "enr-foundation", program_id: "prog-foundation", trainer_user_id: "viewer",
  completion: { ...work.completion, performer_user_id: "viewer", recorded_by_user_id: "viewer",
    segments: [{ category: "ride", measured_minutes: 20 }], notes_pending: false,
    brief_update: { state: "accepted", text: shown.text, stale: false, published: false } } };
const secondWork = { ...firstWork, id: "tpw_b", enrollment_id: "enr-jumping", program_id: "prog-jumping",
  completion: { ...firstWork.completion, brief_update: { ...firstWork.completion.brief_update, text: "Jumping session." } } };

function sharedWork(row) {
  return { ...row, completion: { ...row.completion, brief_update: { ...row.completion.brief_update,
    published: true, published_update_id: publication.id } } };
}

// The old dated queue and the proposed profile options are different real response shapes.
// Each scenario supplies exactly the ready records in its synthetic server, including after a commit.
function readySessions(getRows, truncated = false, shared = () => [], barnDay = day) {
  const ordinary = api.get.getMockImplementation();
  api.get.mockImplementation((url, config) => {
    if (url === "/horses/juniper/feed") return Promise.resolve({ data: { meals: [] } });
    if (url === optionsPath || url === "/training-work/queue") {
      const date = url === optionsPath ? config.params?.date ?? barnDay : config.params.date;
      const rows = getRows(date);
      if (url === optionsPath) return Promise.resolve(scopedOptions(horse.id, date, rows, truncated));
      return Promise.resolve({ data: { date, truncated, open: [], outside_enrollment: [],
        settled_for_this_day: [...rows, ...shared(date)] } });
    }
    if (url === "/training-work/tpw_b/owner-update/preview") {
      return Promise.resolve({ data: { ...shown, work_id: secondWork.id, text: "Jumping session.", preview_version: "jump-digest" } });
    }
    return ordinary(url, config);
  });
}

test("R006 profile discovery requests only this horse and selected day", async () => {
  readySessions(date => date === day ? [firstWork] : []);
  page();
  const choiceReads = () => api.get.mock.calls.filter(([url]) =>
    [optionsPath, "/training/loggable-horses", "/training-work/queue"].includes(url));
  await waitFor(() => expect(choiceReads().map(([url]) => url)).toEqual([optionsPath]));
  expect(choiceReads()[0][1]).toMatchObject({ _expectedUser: "viewer", _expectedBarn: "barn" });
  expect(choiceReads()[0][1].params?.date).toBeUndefined();
  expect(await viewButton()).toBeVisible();
  expect(screen.getByLabelText("Session date")).toHaveValue(day);
  const otherDay = "2026-10-09";
  fireEvent.change(screen.getByLabelText("Session date"), { target: { value: otherDay } });
  expect(await screen.findByText("No updates are ready to preview for this horse on this day.")).toBeVisible();
  expect(choiceReads().map(([url, config]) => [url, config.params?.date]))
    .toEqual([[optionsPath, undefined], [optionsPath, otherDay]]);
  expect(api.post).not.toHaveBeenCalled();
});

test.each([["two returned enrollments", false], ["a limited list without its sibling", true]])(
  "R006 the chooser identifies the chosen enrollment through preview and publish with %s", async (_scenario, limited) => {
    const rows = limited ? [secondWork] : [firstWork, secondWork];
    let ready = rows;
    readySessions(() => ready, limited, () => ready.includes(secondWork) ? [] : [sharedWork(secondWork)]);
    api.post.mockImplementation(async () => {
      ready = rows.filter(row => row.id !== secondWork.id);
      return { data: { ...publication, work_id: secondWork.id, text: "Jumping session.", preview_version: "jump-digest" } };
    });
    page();
    const actions = await screen.findAllByRole("button", { name: /preview update for session/i });
    expect(actions).toHaveLength(rows.length);
    const target = screen.queryByRole("button", { name: new RegExp(secondWork.enrollment_id) });
    expect(target).toBeVisible();
    expect(target.closest("li")).toHaveTextContent(secondWork.enrollment_id);
    if (!limited) {
      const first = screen.getByRole("button", { name: new RegExp(firstWork.enrollment_id) });
      expect(first.closest("li")).toHaveTextContent(firstWork.enrollment_id);
    }
    fireEvent.click(target);
    const panel = await screen.findByRole("region", { name: "Selected update preview" });
    expect(await within(panel).findByText("Jumping session.")).toBeVisible();
    expect(panel).toHaveTextContent(secondWork.enrollment_id);
    expect(preview).not.toHaveBeenCalled();
    expect(api.post).not.toHaveBeenCalled();
    fireEvent.click(within(panel).getByRole("button", { name: "Publish update" }));
    expect(await screen.findByText("Update published in EquineSync.")).toHaveFocus();
    expect(api.post.mock.calls.map(([url, body]) => [url, body])).toEqual([
      ["/training-work/tpw_b/owner-update", { request_id: expect.any(String), preview_version: "jump-digest", goals_shown: true }],
    ]);
    await waitFor(() => expect(screen.queryByRole("button", { name: /enr-jumping/i })).toBeNull());
  });

test("R006 a lost result on returning to Training recovers the same approved command even after the candidate left the list", async () => {
  const otherSession = { ...secondWork, slot: 3 };
  const barnDay = "2026-10-11";
  let ready = [firstWork, otherSession];
  readySessions(date => date === day ? ready : [], false,
    date => date === day && !ready.includes(firstWork) ? [sharedWork(firstWork)] : [], barnDay);
  api.post.mockImplementationOnce(async () => {
    // The server committed A; an unrelated second session is ready on this horse.
    ready = [otherSession];
    throw denied(503);
  }).mockResolvedValueOnce({ data: publication });
  page();
  const date = await screen.findByLabelText("Session date");
  expect(date).toHaveValue(barnDay);
  fireEvent.change(date, { target: { value: day } });
  fireEvent.click(await viewButton());
  fireEvent.click(await screen.findByRole("button", { name: "Publish update" }));
  await screen.findByRole("button", { name: "Retry publication" });
  fireEvent.click(screen.getByRole("button", { name: "Feed" }));
  await screen.findByTestId("horse-feed-panel");
  expect(screen.queryByRole("button", { name: "Retry publication" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Training" }));
  await screen.findByRole("region", { name: "Owner Update Previews" });
  await waitFor(() => expect(screen.queryByRole("button", { name: "Retry publication" })).toBeEnabled());
  const retry = screen.getByRole("button", { name: "Retry publication" });
  expect(api.get.mock.calls.filter(([url]) => url === optionsPath).map(([, config]) => config.params?.date))
    .toEqual([undefined, day, day]);
  expect(api.post).toHaveBeenCalledTimes(1);
  fireEvent.click(retry);
  expect(await screen.findByText("Update published in EquineSync.")).toHaveFocus();
  const [original, recovered] = api.post.mock.calls;
  expect(original[0]).toBe(publishPath);
  expect(original[1]).toEqual({ preview_version: shown.preview_version, request_id: expect.any(String), goals_shown: true });
  expect(recovered).toEqual(original);
  expect(api.post).toHaveBeenCalledTimes(2);
  expect(screen.queryByRole("button", { name: /preview update for session 2/i })).toBeNull();
});

test("R006 a newly active manager opens a fresh approval after an unconfirmed profile publication", async () => {
  readySessions(() => [firstWork]);
  api.post.mockRejectedValueOnce(denied(503)).mockResolvedValueOnce({ data: { ...publication, published_by_user_id: "new-manager" } });
  const view = page();
  fireEvent.click(await viewButton());
  fireEvent.click(await screen.findByRole("button", { name: "Publish update" }));
  await screen.findByRole("button", { name: "Retry publication" });
  mockPerson = { ...mockPerson, id: "new-manager", role: "barn_manager" };
  view.rerender(<MemoryRouter initialEntries={["/horses/juniper?tab=training"]}>
    <Routes><Route path="/horses/:id" element={<HorseProfile />} /></Routes></MemoryRouter>);
  const opener = await viewButton();
  expect(screen.queryByRole("button", { name: "Retry publication" })).toBeNull();
  expect(screen.queryByText(shown.text)).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
  fireEvent.click(opener);
  fireEvent.click(await screen.findByRole("button", { name: "Publish update" }));
  expect(await screen.findByText("Update published in EquineSync.")).toHaveFocus();
  const [original, fresh] = api.post.mock.calls;
  expect(fresh[0]).toBe(publishPath);
  expect(fresh[1].request_id).not.toBe(original[1].request_id);
  expect(fresh[2]).toMatchObject({ _expectedUser: "new-manager", _expectedBarn: "barn" });
});

test.each([
  ["preview read", { code: "update_stale", message: "The session was corrected after the update was accepted." }],
  ["deliberate publish", { code: "already_published", message: "This update is already published.", current: publication }],
])("R006 a typed exclusion on %s refreshes the same dated choices and opens the newly eligible work", async (action, detail) => {
  let ready = [firstWork];
  readySessions(() => ready, true);
  const excludeA = async () => {
    ready = [secondWork];
    throw { response: { status: 409, data: { detail } } };
  };
  const duringPublish = action === "deliberate publish";
  if (duringPublish) {
    api.post.mockImplementationOnce(excludeA);
    preview.mockResolvedValueOnce({ data: shown });
  }
  preview.mockImplementation(excludeA);

  page();
  const chooser = await screen.findByRole("region", { name: "Owner Update Previews" });
  const firstAction = { name: /preview update for session 2.*enr-foundation/i };
  const secondAction = { name: /preview update for session 2.*enr-jumping/i };
  fireEvent.click(await within(chooser).findByRole("button", firstAction));
  if (duringPublish) {
    expect(await within(chooser).findByText(shown.text)).toBeVisible();
    fireEvent.click(within(chooser).getByRole("button", { name: "Publish update" }));
    expect(api.post).toHaveBeenCalledWith(publishPath,
      { preview_version: shown.preview_version, request_id: expect.any(String), goals_shown: true }, expect.any(Object));
  }

  const actor = { _expectedUser: "viewer", _expectedBarn: "barn" };
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === optionsPath))
    .toEqual([[optionsPath, expect.objectContaining(actor)], [optionsPath, expect.objectContaining({ ...actor, params: { date: day } })]]));
  expect(await within(chooser).findByText("This update is no longer ready to preview.")).toBeVisible();
  expect(within(chooser).queryByText(shown.text)).toBeNull();
  expect(within(chooser).queryByText("Update published in EquineSync.")).toBeNull();
  expect(within(chooser).queryByRole("button", { name: "Publish update" })).toBeNull();
  expect(within(chooser).queryByRole("button", firstAction)).toBeNull();
  fireEvent.click(await within(chooser).findByRole("button", secondAction));
  expect(await within(chooser).findByText("Jumping session.")).toBeVisible();
  expect(api.get).toHaveBeenCalledWith(`/training-work/${secondWork.id}/owner-update/preview`,
    expect.objectContaining({ _expectedUser: "viewer", _expectedBarn: "barn" }));
  expect(api.post).toHaveBeenCalledTimes(duringPublish ? 1 : 0);
});

test("R006 a no_audience preview offers no publication or delivery claim", async () => {
  readySessions(() => [firstWork]);
  preview.mockRejectedValue({ response: { status: 409, data: { detail: { code: "no_audience" } } } });
  page();
  fireEvent.click(await viewButton());
  const panel = await screen.findByRole("region", { name: "Selected update preview" });
  expect(await within(panel).findByText("This update is no longer ready to preview.")).toBeVisible();
  expect(within(panel).queryByRole("button", { name: "Publish update" })).toBeNull();
  expect(panel).not.toHaveTextContent(/published|notice was sent|delivered/i);
  expect(await viewButton()).toBeEnabled();
  expect(api.get.mock.calls.filter(([url]) => url === optionsPath)).toHaveLength(1);
  expect(api.post).not.toHaveBeenCalled();
});

test("R006 no_audience on deliberate publish leaves the accepted work in the dated choices", async () => {
  const noAudience = { response: { status: 409, data: { detail: { code: "no_audience" } } } };
  readySessions(() => [firstWork], true);
  preview.mockRejectedValue(noAudience).mockResolvedValueOnce({ data: shown });
  api.post.mockRejectedValueOnce(noAudience);
  page();
  fireEvent.click(await viewButton());
  fireEvent.click(await screen.findByRole("button", { name: "Publish update" }));
  expect(await screen.findByText("This update is no longer ready to preview.")).toBeVisible();
  expect(await viewButton()).toBeEnabled();
  expect(api.get.mock.calls.filter(([url]) => url === optionsPath)).toHaveLength(1);
  expect(screen.queryByRole("button", { name: "Publish update" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Retry publication" })).toBeNull();
  expect(screen.queryByText("Update published in EquineSync.")).toBeNull();
  expect(screen.queryByText("No notice was sent.")).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("R006 a returning Training visit waits for authorized choices before showing a late changed preview", async () => {
  const fresh = { ...shown, text: "A revised accepted update.", preview_version: "revised-digest" };
  let rejectApproval, rejectChoices;
  let committed = false;
  readySessions(() => committed ? [] : [firstWork]);
  preview.mockResolvedValueOnce({ data: shown }).mockResolvedValue({ data: fresh });
  api.post.mockRejectedValueOnce(denied(503))
    .mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectApproval = reject; }))
    .mockImplementationOnce(async () => {
      committed = true;
      return { data: { ...publication, text: fresh.text, preview_version: fresh.preview_version } };
    });
  page();
  fireEvent.click(await viewButton());
  fireEvent.click(await screen.findByRole("button", { name: "Publish update" }));
  fireEvent.click(await screen.findByRole("button", { name: "Retry publication" }));
  const [original, retry] = api.post.mock.calls;
  expect(original).toEqual([publishPath, { request_id: expect.any(String), preview_version: shown.preview_version, goals_shown: true },
    expect.objectContaining({ _expectedUser: "viewer", _expectedBarn: "barn" })]);
  expect(retry).toEqual(original);
  fireEvent.click(screen.getByRole("button", { name: "Feed" }));
  await screen.findByTestId("horse-feed-panel");

  const ordinary = api.get.getMockImplementation();
  let delayReturn = true;
  api.get.mockImplementation((url, config) => {
    if (url === optionsPath && delayReturn) {
      delayReturn = false;
      return new Promise((_resolve, reject) => { rejectChoices = reject; });
    }
    return ordinary(url, config);
  });
  fireEvent.click(screen.getByRole("button", { name: "Training" }));
  await waitFor(() => expect(rejectChoices).toEqual(expect.any(Function)));
  await act(async () => rejectApproval({ response: { status: 409, data: { detail: {
    code: "preview_changed", current: fresh,
  } } } }));
  function expectNoNewApproval() {
    for (const copy of screen.queryAllByText(fresh.text)) expect(copy).not.toBeVisible();
    expect(screen.queryByRole("button", { name: "Publish update" })).toBeNull();
    expect(api.post).toHaveBeenCalledTimes(2);
  }
  expectNoNewApproval();
  await act(async () => rejectChoices(denied(503)));
  const failure = await screen.findByText("Owner update previews could not be loaded.");
  expectNoNewApproval();
  fireEvent.click(within(failure.closest('[role="alert"]')).getByRole("button", { name: "Try again" }));
  const authorized = await viewButton();
  if (!screen.queryByRole("button", { name: "Publish update" })) fireEvent.click(authorized);
  expect(await screen.findByText(fresh.text)).toBeVisible();
  expect(api.post).toHaveBeenCalledTimes(2);
  fireEvent.click(screen.getByRole("button", { name: "Publish update" }));
  expect(await screen.findByText("Update published in EquineSync.")).toHaveFocus();
  const [url, body, config] = api.post.mock.calls[2];
  expect(url).toBe(publishPath);
  expect(body).toEqual({ preview_version: fresh.preview_version, request_id: expect.any(String), goals_shown: true });
  expect(body.request_id).not.toBe(original[1].request_id);
  expect(config).toMatchObject({ _expectedUser: "viewer", _expectedBarn: "barn" });
});

test("R006 a staff co-owner publishing a replacement refreshes the mounted family copy from its own read", async () => {
  const previous = { id: "previous", work_id: work.id, horse_id: horse.id, date: day, text: "Earlier shared work.",
    revision: 1, cadence: "weekly", changed_since_shared: true, delivery: publication.delivery };
  const updated = { ...previous, id: publication.id, text: shown.text, revision: 2, corrected: true, changed_since_shared: false };
  const familyAnswer = row => ({ data: { horse_id: horse.id, items: [row] } });
  let committed = false, answerRead;
  readySessions(() => committed ? [] : [firstWork]);
  const ordinary = api.get.getMockImplementation();
  const familyRead = jest.fn().mockResolvedValueOnce(familyAnswer(previous))
    .mockImplementation(() => new Promise(resolve => { answerRead = resolve; }));
  api.get.mockImplementation((url, config) => {
    if (url !== familyPath) return ordinary(url, config);
    if (config?.params?.view === "family") return familyRead(config);
    return Promise.resolve(familyAnswer({ ...publication, text: "Staff history only." }));
  });
  const coOwner = { user_id: "viewer", name: "Avery" };
  preview.mockResolvedValue({ data: { ...shown, audience: [coOwner], replaces_update_id: previous.id,
    in_app_audience: { owners: [coOwner], wards: [], reader_count: 1 } } });
  api.post.mockImplementationOnce(async () => {
    committed = true;
    return { data: { ...publication, revision: 2, corrected: true, audience_user_ids: ["viewer"] } };
  });
  page();
  expect(await screen.findByText(previous.text)).toBeVisible();
  fireEvent.click(await viewButton());
  fireEvent.click(await screen.findByRole("button", { name: "Publish update" }));
  expect(await screen.findByText("Update published in EquineSync.")).toHaveFocus();
  await waitFor(() => expect(familyRead).toHaveBeenCalledTimes(2));
  const awaitingFamily = screen.queryByRole("region", { name: "Training Program Updates" });
  if (awaitingFamily) expect(within(awaitingFamily).queryByText(updated.text)).toBeNull();
  await act(async () => answerRead(familyAnswer(updated)));
  const panel = screen.getByRole("region", { name: "Training Program Updates" });
  expect(within(panel).getByText(updated.text)).toBeVisible();
  expect(within(panel).getByText("Revision 2")).toBeVisible();
  expect(within(panel).queryByText(previous.text)).toBeNull();
  expect(screen.queryByText("Staff history only.")).toBeNull();
  expect(api.get.mock.calls.filter(([url]) => url === familyPath).every(([, c]) => c.params.view === "family")).toBe(true);
  expect(screen.getByText("Update published in EquineSync.")).toHaveFocus();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("R006 a confirmed receipt survives its chooser refresh but waits for access on a returning Training visit", async () => {
  const receipt = "Update published in EquineSync.";
  const context = `Enrollment ${firstWork.enrollment_id}`;
  let finishRefresh, failReturn;
  readySessions(() => [firstWork, secondWork]);
  const ordinary = api.get.getMockImplementation();
  const choices = jest.fn()
    .mockResolvedValueOnce(scopedOptions(horse.id, day, [firstWork, secondWork]))
    .mockImplementationOnce(() => new Promise(resolve => { finishRefresh = resolve; }))
    .mockImplementationOnce(() => new Promise((_resolve, reject) => { failReturn = reject; }))
    .mockResolvedValueOnce(scopedOptions(horse.id, day, [secondWork]))
    .mockRejectedValueOnce(denied(404));
  api.get.mockImplementation((url, config) => url === optionsPath ? choices(config) : ordinary(url, config));
  api.post.mockResolvedValueOnce({ data: publication });

  page();
  fireEvent.click(await screen.findByRole("button", { name: new RegExp(context) }));
  fireEvent.click(await screen.findByRole("button", { name: "Publish update" }));
  await waitFor(() => expect(finishRefresh).toEqual(expect.any(Function)));
  expect(screen.getByText(receipt)).toHaveFocus();
  expect(screen.getByText(context)).toBeVisible();
  await act(async () => finishRefresh(scopedOptions(horse.id, day, [secondWork])));
  expect(screen.getByText(receipt)).toBeVisible();
  async function returnToTraining() {
    fireEvent.click(screen.getByRole("button", { name: "Feed" }));
    await screen.findByTestId("horse-feed-panel");
    fireEvent.click(screen.getByRole("button", { name: "Training" }));
  }
  await returnToTraining();
  await waitFor(() => expect(failReturn).toEqual(expect.any(Function)));

  function expectReceiptHidden() {
    for (const text of [receipt, context]) {
      for (const copy of screen.queryAllByText(text)) expect(copy).not.toBeVisible();
    }
    expect(screen.queryByRole("button", { name: "Publish update" })).toBeNull();
  }
  expectReceiptHidden();
  await act(async () => failReturn(denied(503)));
  const failure = await screen.findByText("Owner update previews could not be loaded.");
  expectReceiptHidden();
  fireEvent.click(within(failure.closest('[role="alert"]')).getByRole("button", { name: "Try again" }));
  expect(await screen.findByText(receipt)).toHaveFocus();
  expect(screen.getByText(context)).toBeVisible();
  await returnToTraining();
  expect(await screen.findByText("These previews are unavailable.")).toBeVisible();
  expectReceiptHidden();
  for (const [config] of choices.mock.calls) expect(config).toMatchObject({ _expectedUser: "viewer", _expectedBarn: "barn" });
  expect(choices.mock.calls.map(([config]) => config.params?.date)).toEqual([undefined, day, day, day, day]);
  expect(api.post.mock.calls).toEqual([[publishPath, { preview_version: shown.preview_version, request_id: expect.any(String), goals_shown: true },
    expect.objectContaining({ _expectedUser: "viewer", _expectedBarn: "barn" })]]);
});

test("R006 a returning Training visit reports an excluded exact retry after its dated choices are authorized", async () => {
  const outcome = "This update is no longer ready to preview.";
  const firstAction = { name: /preview update for session 2.*enr-foundation/i };
  const secondAction = { name: /preview update for session 2.*enr-jumping/i };
  let rejectRetry, resolveReturningChoices, resolveFreshChoices;
  let ready = [firstWork];
  readySessions(() => ready, true);
  api.post.mockRejectedValueOnce(denied(503))
    .mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectRetry = reject; }));

  page();
  fireEvent.click(await screen.findByRole("button", firstAction));
  fireEvent.click(await screen.findByRole("button", { name: "Publish update" }));
  fireEvent.click(await screen.findByRole("button", { name: "Retry publication" }));
  const [original, retry] = api.post.mock.calls;
  expect(original).toEqual([publishPath, { request_id: expect.any(String), preview_version: shown.preview_version, goals_shown: true },
    expect.objectContaining({ _expectedUser: "viewer", _expectedBarn: "barn" })]);
  expect(retry).toEqual(original);
  fireEvent.click(screen.getByRole("button", { name: "Feed" }));
  await screen.findByTestId("horse-feed-panel");

  const ordinary = api.get.getMockImplementation();
  api.get.mockImplementation((url, config) => {
    if (url === optionsPath && !resolveReturningChoices) {
      // Capture the already-generated page. Network delivery crosses the exclusion.
      const oldPage = scopedOptions(horse.id, config.params.date, ready, true);
      return new Promise(resolve => { resolveReturningChoices = () => resolve(oldPage); });
    }
    if (url === optionsPath && !resolveFreshChoices) {
      const newPage = scopedOptions(horse.id, config.params.date, ready, true);
      return new Promise(resolve => { resolveFreshChoices = () => resolve(newPage); });
    }
    return ordinary(url, config);
  });
  fireEvent.click(screen.getByRole("button", { name: "Training" }));
  await waitFor(() => expect(resolveReturningChoices).toEqual(expect.any(Function)));
  const chooser = screen.getByRole("region", { name: "Owner Update Previews" });
  const returningOptions = api.get.mock.calls.filter(([url]) => url === optionsPath).at(-1);
  expect(returningOptions).toEqual([optionsPath,
    expect.objectContaining({ params: { date: day }, _expectedUser: "viewer", _expectedBarn: "barn" })]);

  function expectOldPreviewHidden() {
    expect(within(chooser).queryByText(shown.text)).toBeNull();
    expect(within(chooser).queryByText(`Enrollment ${firstWork.enrollment_id}`)).toBeNull();
    expect(within(chooser).queryByRole("button", { name: /^(Publish update|Retry publication)$/ })).toBeNull();
    expect(within(chooser).queryByText("Update published in EquineSync.")).toBeNull();
  }
  expectOldPreviewHidden();
  ready = [secondWork];
  await act(async () => rejectRetry({ response: { status: 409, data: { detail: {
    code: "already_published", current: { ...publication, published_by_user_id: "another-manager" },
  } } } }));
  expect(within(chooser).getByText("Loading owner update previews…")).toBeVisible();
  expect(within(chooser).queryByRole("region", { name: "Selected update preview" })).toBeNull();
  expectOldPreviewHidden();
  expect(within(chooser).queryByText(outcome)).toBeNull();

  const replacementStarted = Boolean(resolveFreshChoices);
  await act(async () => resolveReturningChoices());
  expect(within(chooser).queryByRole("button", firstAction)).toBeNull();
  expectOldPreviewHidden();
  expect(within(chooser).queryByText(outcome)).toBeNull();
  expect(within(chooser).queryByRole("button", secondAction)).toBeNull();
  const loads = () => api.get.mock.calls.filter(([url]) => url === optionsPath);
  expect(replacementStarted).toBe(true);
  expect(loads()).toHaveLength(3);
  expect(loads()[2]).toEqual([optionsPath,
    expect.objectContaining({ params: { date: day }, _expectedUser: "viewer", _expectedBarn: "barn" })]);
  await act(async () => resolveFreshChoices());
  const next = await within(chooser).findByRole("button", secondAction);
  const notice = await within(chooser).findByText(outcome);
  expect(notice).toBeVisible();
  expect(notice).toHaveFocus();
  expectOldPreviewHidden();
  expect(within(chooser).queryByRole("button", firstAction)).toBeNull();
  fireEvent.click(next);
  expect(await within(chooser).findByText("Jumping session.")).toBeVisible();
  expect(api.get).toHaveBeenCalledWith(`/training-work/${secondWork.id}/owner-update/preview`,
    expect.objectContaining({ _expectedUser: "viewer", _expectedBarn: "barn" }));
  expect(loads()).toHaveLength(3);
  expect(api.post.mock.calls).toEqual([original, original]);
});


test("R006 the horse profile loads eligible session 1001 and previews only that exact work", async () => {
  const firstPage = Array.from({ length: 1000 }, (_, i) => ({
    id: `tpw_page_${i + 1}`, enrollment_id: `enr-page-${i + 1}`, date: day, slot: 2,
  }));
  const target = { id: "tpw_page_1001", enrollment_id: "enr-page-1001", date: day, slot: 2 };
  const cursor = "opaque-chooser-continuation";
  const targetPath = `/training-work/${target.id}/owner-update/preview`;
  const targetText = "The accepted brief for session 1001.";
  const ordinary = api.get.getMockImplementation();

  api.get.mockImplementation((url, config) => {
    if (url === optionsPath) {
      if (!config.params) {
        const first = scopedOptions(horse.id, day, firstPage, true);
        return Promise.resolve({ data: { ...first.data, next_cursor: cursor } });
      }
      if (config.params.date === day && config.params.cursor === cursor) {
        return Promise.resolve(scopedOptions(horse.id, day, [target]));
      }
      return Promise.reject(denied(422));
    }
    if (url === targetPath) {
      return Promise.resolve({ data: { ...shown, work_id: target.id, text: targetText, preview_version: "page-1001-digest" } });
    }
    return ordinary(url, config);
  });

  page();
  const chooser = await screen.findByRole("region", { name: "Owner Update Previews" });
  const list = within(chooser).getByRole("list");
  expect(within(list).getAllByRole("button")).toHaveLength(1000);
  expect(list).not.toHaveTextContent("Enrollment enr-page-1001");

  const more = within(chooser).getByText("Load more sessions", { selector: "button" });
  expect(more).toHaveAccessibleName("Load more sessions");
  expect(more).toBeVisible();
  await act(async () => { fireEvent.click(more); });
  expect(list.children).toHaveLength(1001);
  const choice = within(list.lastElementChild).getByRole("button", {
    name: `Preview update for session 2 · ${day} · Enrollment enr-page-1001`,
  });
  expect(within(list.children[999]).getByRole("button", {
    name: `Preview update for session 2 · ${day} · Enrollment enr-page-1000`,
  })).toBeVisible();
  expect(api.get.mock.calls.filter(([url]) => url === optionsPath).map(([, config]) => config.params))
    .toEqual([undefined, { date: day, cursor }]);

  fireEvent.click(choice);
  const panel = await screen.findByRole("region", { name: "Selected update preview" });
  expect(await within(panel).findByText(targetText)).toBeVisible();
  expect(panel).toHaveTextContent(target.enrollment_id);
  expect(api.get.mock.calls.filter(([url]) => url.endsWith("/owner-update/preview")).map(([url]) => url))
    .toEqual([targetPath]);
  expect(api.post).not.toHaveBeenCalled();
}, 60_000); // Allow the real 1,001-choice render and DOM assertions on slower runners.

test("a failed continuation keeps its choices and a late retry cannot replace a different day", async () => {
  const otherDay = "2026-10-09";
  const cursor = "second-page";
  const first = scopedOptions(horse.id, day, [firstWork], true);
  const other = { ...firstWork, id: "other-day", date: otherDay, slot: 3 };
  let finish;
  const continuation = jest.fn().mockRejectedValueOnce(denied(503)).mockImplementationOnce(
    () => new Promise(resolve => { finish = resolve; }));
  const ordinary = api.get.getMockImplementation();
  api.get.mockImplementation((url, config) => {
    if (url !== optionsPath) return ordinary(url, config);
    if (!config.params) return Promise.resolve({ data: { ...first.data, next_cursor: cursor } });
    if (config.params.cursor) return continuation(config.params);
    return Promise.resolve(scopedOptions(horse.id, otherDay, [other]));
  });

  page();
  fireEvent.click(await screen.findByRole("button", { name: /^Load more/i }));
  const retry = await screen.findByRole("button", { name: /retry loading more sessions/i });
  expect(await viewButton()).toBeEnabled();
  fireEvent.click(retry);
  expect(continuation.mock.calls).toEqual([[{ date: day, cursor }], [{ date: day, cursor }]]);
  fireEvent.change(screen.getByLabelText("Session date"), { target: { value: otherDay } });
  const current = await screen.findByRole("button", { name: /Preview update for session 3/ });
  await act(async () => finish(scopedOptions(horse.id, day, [secondWork])));
  expect(current).toBeVisible();
  expect(screen.queryByRole("button", { name: /Preview update for session 2/ })).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("a refused continuation clears the loaded choices and the selected preview", async () => {
  const first = scopedOptions(horse.id, day, [firstWork], true);
  const ordinary = api.get.getMockImplementation();
  api.get.mockImplementation((url, config) => {
    if (url !== optionsPath) return ordinary(url, config);
    return config.params?.cursor ? Promise.reject(denied(403)) :
      Promise.resolve({ data: { ...first.data, next_cursor: "next" } });
  });
  page();
  fireEvent.click(await viewButton());
  expect(await screen.findByText(shown.text)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: /^Load more/i }));
  expect(await screen.findByText("These previews are unavailable.")).toBeVisible();
  expect(screen.queryByRole("button", { name: /Preview update for session/ })).toBeNull();
  expect(screen.queryByText(shown.text)).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

function deferredPage() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

function pagedChoices(continuation, reload) {
  const first = scopedOptions(horse.id, day, [firstWork], true);
  readySessions(() => []);
  const ordinary = api.get.getMockImplementation();
  api.get.mockImplementation((url, config) => {
    if (url !== optionsPath) return ordinary(url, config);
    if (config.params?.cursor) return continuation();
    if (config.params?.date) return reload();
    return Promise.resolve({ data: { ...first.data, next_cursor: "next" } });
  });
}

test("an invalid continuation clears the old preview and rereads the same day under current publisher authority", async () => {
  const fresh = deferredPage();
  const reload = jest.fn(() => fresh.promise);
  pagedChoices(() => Promise.reject({ response: { status: 422, data: { detail: "Invalid update options cursor." } } }), reload);
  page("barn_manager");
  fireEvent.click(await viewButton());
  expect(await screen.findByText(shown.text)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Load more sessions" }));
  await waitFor(() => expect(reload).toHaveBeenCalledTimes(1));
  expect(screen.queryByText(shown.text)).toBeNull();
  expect(screen.queryByRole("button", { name: /Preview update for session/ })).toBeNull();
  expect(screen.queryByRole("button", { name: "Retry loading more sessions" })).toBeNull();
  await act(async () => fresh.resolve(scopedOptions(horse.id, day, [secondWork])));
  fireEvent.click(await viewButton());
  expect(await screen.findByText("Jumping session.")).toBeVisible();
  expect(api.get.mock.calls.filter(([url]) => url === optionsPath).map(([, config]) => config.params))
    .toEqual([undefined, { date: day, cursor: "next" }, { date: day }]);
  expect(api.post).not.toHaveBeenCalled();
});

test("keyboard paging retains focus on retry, appends the next choice and opens and closes its preview", async () => {
  const user = userEvent.setup();
  const failed = deferredPage(), next = deferredPage();
  const continuation = jest.fn().mockReturnValueOnce(failed.promise).mockReturnValueOnce(next.promise);
  pagedChoices(continuation);
  page();
  const more = await screen.findByRole("button", { name: "Load more sessions" });
  more.focus();
  await user.keyboard("{Enter}");
  expect(screen.getByRole("button", { name: "Loading more sessions…" })).toHaveFocus();
  await act(async () => failed.reject(denied(503)));
  expect(screen.getByRole("button", { name: "Retry loading more sessions" })).toHaveFocus();
  await user.keyboard("{Enter}");
  await act(async () => next.resolve(scopedOptions(horse.id, day, [secondWork])));
  const appended = screen.getByRole("button", { name: /Enrollment enr-jumping/ });
  expect(screen.getByRole("button", { name: /Enrollment enr-foundation/ })).toBeVisible();
  expect(appended).toHaveFocus();
  await user.keyboard("{Enter}");
  expect(await screen.findByRole("heading", { name: "Update Preview" })).toHaveFocus();
  expect(screen.getByText("Jumping session.")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Close preview" }));
  expect(appended).toHaveFocus();
  expect(api.post).not.toHaveBeenCalled();
});

test("an appended page keeps focus on the field the operator moved to", async () => {
  const user = userEvent.setup();
  const next = deferredPage();
  pagedChoices(() => next.promise);
  page();
  const more = await screen.findByRole("button", { name: "Load more sessions" });
  more.focus();
  await user.keyboard("{Enter}");
  const date = screen.getByLabelText("Session date");
  date.focus();
  await act(async () => next.resolve(scopedOptions(horse.id, day, [secondWork])));
  expect(screen.getByRole("button", { name: /Enrollment enr-jumping/ })).toBeVisible();
  expect(date).toHaveFocus();
});
