import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import Lessons from "./Lessons";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), delete: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true, status: "ready", guardLeave: fn => fn() }) }));
jest.mock("../components/QuickAddSheet", () => () => null);
jest.mock("../components/TrainerPackagesPanel", () => () => null);

const path = "/calendar-import/connections";
const removablePath = "/calendar-import/removable-connections";
const availabilityPath = "/calendar-import/availability";
const own = { id: "connection-1", trainer_user_id: "trainer", supplier_name: "Tess Manager", label: "Private calendar",
  can_use: true, can_disconnect: true, status: "saved", last_fetched_at: null };
const secret = "https://calendar.example.test/private/fictional-marker";
const row = { key: "ev01", kind: "lesson", status: "ready", title: "Lesson with Avery", rider_id: "r1", start: "2026-11-23T09:00:00-06:00", reasons: [] };
const riders = [{ id: "r1", full_name: "Avery Rider" }, { id: "r2", full_name: "Second Rider" }];
const horses = [{ id: "h1", name: "Juniper" }];
const participantOptions = {
  riders: riders.map(({ id, full_name }) => ({ id, name: full_name })),
  horses,
};
const staff = [{ id: "trainer", role: "trainer", full_name: "Taylor Trainer" }];
const retained = { id: own.id, label: own.label };
const retentionOnly = { file_import: false, private_links: false, can_supply: false, disconnect_only: true };
let listing;
let removable;
let availability;

function setUser(role = "trainer") {
  availability = { ...availability, can_select_trainer: ["admin", "barn_manager"].includes(role) };
  useAuth.mockReturnValue({ user: { id: role === "trainer" ? "trainer" : "viewer", role, barn_id: "barn" } });
}
function openPage() { return render(<MemoryRouter><Lessons /></MemoryRouter>); }
async function panel() {
  const chooser = await screen.findByRole("region", { name: "Calendar import" });
  const link = within(chooser).queryByRole("button", { name: "Private Link" });
  if (link) fireEvent.click(link);
  return screen.findByRole("region", { name: "Private calendar links" });
}
function button(name) { return screen.getByRole("button", { name }); }
beforeEach(() => {
  jest.resetAllMocks();
  setUser();
  availability = { file_import: true, private_links: true, can_supply: true };
  listing = { can_supply: true, connections: [own] };
  removable = [];
  api.get.mockImplementation(async url => {
    if (url === availabilityPath) {
      if (!availability) throw { response: { status: 404 } };
      return { data: availability };
    }
    if (url === path) {
      if (listing instanceof Error) throw listing;
      return { data: await listing };
    }
    if (url === removablePath) return { data: { connections: removable } };
    if (url === "/staff-portal/staff-directory") return { data: staff };
    if (url === "/calendar-import/trainer-options") return { data: { trainers: staff.map(({ id, full_name }) => ({ id, full_name })) } };
    if (url === "/riders") return { data: riders };
    if (url === "/horses") return { data: horses };
    if (url === "/safety-stops/record-flags") return { data: { flags: [] } };
    return { data: [] };
  });
});

test.each([Object.assign(new Error(), { response: { status: 404 } }), { connections: "unexpected" }])(
  "the Lessons screen hides the importer unless its gated endpoint offers connections", async unavailable => {
    listing = unavailable;
    openPage();
    fireEvent.click(await screen.findByRole("button", { name: "Private Link" }));
    await waitFor(() => expect(api.get).toHaveBeenCalledWith(path, expect.any(Object)));
    await act(async () => {});
    expect(screen.queryByRole("region", { name: "Private calendar links" })).toBeNull();
    expect(api.post).not.toHaveBeenCalled();
  });

test("management chooses a trainer and saves the masked link only in the request body", async () => {
  setUser("barn_manager");
  listing = { can_supply: true, connections: [] };
  api.post.mockImplementation(async () => { listing.connections = [own]; return { data: own }; });
  openPage(); await panel();
  const field = screen.getByLabelText("Private calendar link");
  expect(field.type).toBe("password");
  expect(field.closest("[data-sentry-block]")).toBeTruthy();
  expect(button("Save Link")).toBeDisabled();
  fireEvent.change(field, { target: { value: secret } });
  expect(button("Save Link")).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Trainer for this calendar"), { target: { value: "trainer" } });
  fireEvent.click(button("Save Link"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(path, { trainer_user_id: "trainer", url: secret }, expect.any(Object)));
  expect(field).toHaveValue("");
  expect(await screen.findByText(/Tess Manager/)).toBeInTheDocument();
  expect(document.body).not.toHaveTextContent(secret);
  expect(JSON.stringify(localStorage)).not.toContain(secret);
  expect(JSON.stringify(sessionStorage)).not.toContain(secret);
});

test("a manager can retry a failed trainer roster while existing links remain usable", async () => {
  setUser("barn_manager");
  const get = api.get.getMockImplementation();
  let failed = false;
  api.get.mockImplementation(async (url, ...args) => {
    if (url === "/calendar-import/trainer-options" && !failed) {
      failed = true;
      throw { response: { status: 503 } };
    }
    return get(url, ...args);
  });
  openPage();
  await panel();
  fireEvent.change(screen.getByLabelText("Private calendar link"), { target: { value: secret } });
  expect(button("Save Link")).toBeDisabled();
  for (const control of ["Preview", "Replace Link", "Disconnect"]) expect(button(control)).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: /retry.*trainer/i }));
  const picker = screen.getByLabelText("Trainer for this calendar");
  await within(picker).findByRole("option", { name: "Taylor Trainer" });
  fireEvent.change(picker, { target: { value: "trainer" } });
  fireEvent.change(screen.getByLabelText("Private calendar link"), { target: { value: secret } });
  expect(button("Save Link")).toBeEnabled();
  expect(button("Preview")).toBeEnabled();
  expect(api.get.mock.calls.filter(([url]) => url === "/calendar-import/trainer-options")).toHaveLength(2);
});

test.each(["file", "link"])("a stale manager target refreshes only the authorized %s trainer choices", async source => {
  setUser("barn_manager");
  const file = source === "file";
  const options = "/calendar-import/trainer-options";
  const get = api.get.getMockImplementation();
  const replacement = { id: "visiting", full_name: "Robin Vale" };
  let finishRoster;
  const refreshedRoster = new Promise(resolve => { finishRoster = resolve; });
  let stale = false;
  api.get.mockImplementation((url, ...args) => url === options && stale ? refreshedRoster : get(url, ...args));
  const invalidInput = file
    ? { code: "not_a_calendar", message: "That isn't a calendar file. Choose an .ics file from your calendar." }
    : { code: "calendar_link_invalid", message: "Enter a valid private HTTPS calendar link." };
  api.post.mockRejectedValueOnce({ response: { status: 422, data: { detail: invalidInput } } })
    .mockImplementationOnce(async () => {
      stale = true;
      throw { response: { status: 422, data: { detail: file ?
        "Choose a current trainer at this barn." : { code: "calendar_link_invalid_target", message: "Choose a current trainer in this barn." } } } };
    })
    .mockResolvedValueOnce({ data: file ? { rows: [], participant_options: participantOptions } : own });
  openPage();
  if (!file) await panel();
  const label = file ? "Trainer for this file" : "Trainer for this calendar";
  const submit = () => button(file ? "Preview File" : "Save Link");
  const enterLink = (value = secret) => fireEvent.change(screen.getByLabelText("Private calendar link"), { target: { value } });
  const chooseFile = text => fireEvent.change(screen.getByLabelText("Calendar file (.ics)"), {
    target: { files: [new File([text], "ordinary.ics")] },
  });
  const choose = async (name, id) => {
    const picker = await screen.findByLabelText(label);
    await within(picker).findByRole("option", { name });
    fireEvent.change(picker, { target: { value: id } });
  };
  await choose("Taylor Trainer", "trainer");
  if (file) chooseFile("ordinary text");
  else enterLink("http://calendar.example.test/demo");
  const gets = url => api.get.mock.calls.filter(([request]) => request === url).length;
  const directoryLoads = gets("/staff-portal/staff-directory");
  fireEvent.click(submit());
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  const input = file ? "Calendar file (.ics)" : "Private calendar link";
  await waitFor(() => expect(screen.getByLabelText(input)).toBeEnabled());
  expect(screen.getByLabelText(label)).toHaveValue("trainer");
  if (file) chooseFile("BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n");
  else enterLink();
  await waitFor(() => expect(submit()).toBeEnabled());
  expect(screen.getByLabelText(label)).toHaveValue("trainer");
  expect(gets(options)).toBe(1);

  fireEvent.click(submit());
  await waitFor(() => expect(gets(options)).toBe(2));
  if (!file) {
    await waitFor(() => expect(button("Preview")).toBeEnabled());
    expect(button("Replace Link")).toBeEnabled();
    expect(button("Disconnect")).toBeEnabled();
  }
  await act(async () => finishRoster({ data: { trainers: [replacement] } }));
  await within(screen.getByLabelText(label)).findByRole("option", { name: replacement.full_name });
  expect(screen.getByLabelText(label)).toHaveValue("");
  if (!file) {
    await waitFor(() => expect(button("Preview")).toBeEnabled());
    expect(button("Replace Link")).toBeEnabled();
    enterLink();
  }
  expect(submit()).toBeDisabled();
  await choose(replacement.full_name, replacement.id);
  fireEvent.click(submit());
  await waitFor(() => expect(api.post).toHaveBeenLastCalledWith(file ? "/calendar-import/preview" : path,
    expect.objectContaining({ trainer_user_id: replacement.id }), expect.any(Object)));
  expect(gets(options)).toBe(2);
  expect(gets("/staff-portal/staff-directory")).toBe(directoryLoads);
});

test.each(["save", "replace", "disconnect"])("confirmed %s is reflected across a source switch while work is pending", async action => {
  const existing = { ...own, status: "ready" };
  const isSave = action === "save";
  listing = { can_supply: true, connections: isSave ? [] : [existing] };
  let finishMutation, finishRefresh;
  const refresh = new Promise(resolve => { finishRefresh = resolve; });
  const get = api.get.getMockImplementation();
  let refreshing = false;
  api.get.mockImplementation((url, ...args) => url === path && refreshing ? refresh : get(url, ...args));
  const method = { save: api.post, replace: api.put, disconnect: api.delete }[action];
  method.mockImplementationOnce(() => new Promise(resolve => { finishMutation = resolve; }));
  openPage();
  await panel();
  if (action === "disconnect") {
    fireEvent.click(button("Disconnect"));
    fireEvent.click(button("Confirm Disconnect"));
  } else {
    if (action === "replace") fireEvent.click(button("Replace Link"));
    fireEvent.change(screen.getByLabelText(isSave ? "Private calendar link" : "Replacement calendar link"),
      { target: { value: secret } });
    fireEvent.click(button(isSave ? "Save Link" : "Save Replacement"));
  }
  expect(method).toHaveBeenCalledTimes(1);
  const switchAwayAndBack = () => {
    if (button("File").disabled) return; // Blocking switches during a mutation is also valid.
    fireEvent.click(button("File"));
    expect(screen.getByLabelText("Calendar file (.ics)")).toBeInTheDocument();
    fireEvent.click(button("Private Link"));
  };
  if (action !== "replace") {
    switchAwayAndBack();
    await screen.findByRole("region", { name: "Private calendar links" });
  }
  await act(async () => {
    refreshing = true;
    finishMutation({ data: action === "disconnect" ? {} : own });
  });
  if (action === "replace") switchAwayAndBack();
  await act(async () => {
    listing = { can_supply: true, connections: action === "disconnect" ? [] : [own] };
    refreshing = false;
    finishRefresh({ data: listing });
  });
  const result = within(await screen.findByRole("region", { name: "Private calendar links" }));
  await waitFor(() => {
    if (action === "disconnect") expect(result.queryByRole("heading", { name: /connection-1/ })).toBeNull();
    else expect(result.getByRole("group", { name: /connection-1/ })).toHaveTextContent("· Saved");
  });
});

test("a target may disconnect another supplier's link but cannot preview or replace it", async () => {
  listing.connections = [{ ...own, can_use: false }];
  api.delete.mockImplementation(async () => { listing.connections = []; return { data: {} }; });
  openPage(); const area = within(await panel());
  expect(area.getByText(/Tess Manager/)).toBeInTheDocument();
  expect(area.queryByRole("button", { name: "Preview" })).toBeNull();
  expect(area.queryByRole("button", { name: "Replace Link" })).toBeNull();
  fireEvent.click(area.getByRole("button", { name: "Disconnect" }));
  expect(api.delete).not.toHaveBeenCalled();
  fireEvent.click(area.getByRole("button", { name: "Confirm Disconnect" }));
  await waitFor(() => expect(api.delete).toHaveBeenCalledWith(path + "/connection-1", expect.any(Object)));
  await waitFor(() => expect(area.queryByText(/Tess Manager/)).toBeNull());
});

test("a barn owner can remove a listed link without a save form or use controls", async () => {
  setUser("barn_owner");
  availability = { file_import: false, private_links: true, can_supply: false };
  listing = { can_supply: false, connections: [{ ...own, can_use: false }] };
  openPage(); const area = within(await panel());
  expect(area.getByRole("button", { name: "Disconnect" })).toBeInTheDocument();
  expect(area.queryByLabelText("Private calendar link")).toBeNull();
  expect(area.queryByRole("button", { name: "Preview" })).toBeNull();
  api.delete.mockImplementation(async () => { listing.connections = []; return { data: {} }; });
  fireEvent.click(area.getByRole("button", { name: "Disconnect" }));
  fireEvent.click(area.getByRole("button", { name: "Confirm Disconnect" }));
  expect(await screen.findByText("Calendar link disconnected.")).toBeInTheDocument();
});

test("after rollback a fresh Lessons screen can disconnect just one of two same-label links", async () => {
  availability = retentionOnly;
  const second = { ...retained, id: "connection-2" };
  removable = [retained, second];
  api.delete.mockImplementation(async () => {
    removable = [retained];
    return { data: { disconnected: true } };
  });
  openPage();
  const firstChoice = await screen.findByRole("group", { name: /Private calendar.*connection-1/ });
  const secondChoice = screen.getByRole("group", { name: /Private calendar.*connection-2/ });
  expect(firstChoice).toHaveTextContent(retained.id);
  expect(secondChoice).toHaveTextContent(second.id);
  expect(screen.queryByLabelText(/calendar file|private calendar link/i)).toBeNull();
  expect(screen.queryByRole("button", { name: /preview|replace link|save link|confirm import/i })).toBeNull();
  expect(screen.queryByText(/Tess Manager|Lesson with Avery|Last fetch succeeded/)).toBeNull();
  fireEvent.click(within(secondChoice).getByRole("button", { name: "Disconnect" }));
  expect(api.delete).not.toHaveBeenCalled();
  fireEvent.click(button("Confirm Disconnect"));

  await waitFor(() => expect(screen.queryByRole("group", { name: /connection-2/ })).toBeNull());
  expect(screen.getByRole("group", { name: /connection-1/ })).toBeInTheDocument();
  const scope = expect.objectContaining({ _expectedUser: "trainer", _expectedBarn: "barn" });
  expect(api.delete).toHaveBeenCalledTimes(1);
  expect(api.delete).toHaveBeenCalledWith(path + "/" + second.id, scope);
  expect(api.get.mock.calls.filter(([url]) => url === removablePath)).toEqual([[removablePath, scope], [removablePath, scope]]);
  expect(api.get).not.toHaveBeenCalledWith(path, expect.anything());
  expect(api.post).not.toHaveBeenCalled();
  expect(api.put).not.toHaveBeenCalled();
});

test.each([
  ["recovered", false], ["empty", false], ["forbidden", false], ["recovered", true],
])("fresh Lessons can retry retained inventory until %s with file import enabled=%s", async (outcome, fileEnabled) => {
  availability = { ...retentionOnly, file_import: fileEnabled, can_supply: fileEnabled };
  const get = api.get.getMockImplementation();
  const detail = `${secret} ${own.supplier_name} ${row.title}`;
  let unavailable = true;
  api.get.mockImplementation(async (url, ...args) => {
    if (url !== removablePath) return get(url, ...args);
    if (unavailable) throw { response: { status: 503, data: { detail } } };
    if (outcome === "forbidden") throw { response: { status: 403, data: { detail } } };
    return get(url, ...args);
  });
  if (outcome === "recovered") removable = [retained];

  openPage();
  const chooserName = "Saved Calendar Connections";
  const retryName = "Retry Connection List";
  const chooser = await screen.findByRole("region", { name: chooserName });
  const retry = within(chooser).getByRole("button", { name: retryName });
  expect(screen.queryByRole("button", { name: "Disconnect" })).toBeNull();
  expect(screen.queryByText(retained.id, { exact: false })).toBeNull();
  if (fileEnabled) {
    const ics = "BEGIN:VCALENDAR\r\nEND:VCALENDAR";
    api.post.mockResolvedValueOnce({ data: { participant_options: participantOptions, rows: [row] } });
    fireEvent.change(screen.getByLabelText("Calendar file (.ics)"), {
      target: { files: [new File([ics], "lessons.ics")] },
    });
    await waitFor(() => expect(button("Preview File")).toBeEnabled());
    fireEvent.click(button("Preview File"));
    expect(await screen.findByRole("checkbox", { name: "Import Lesson with Avery" })).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(api.post).toHaveBeenCalledWith("/calendar-import/preview", { ics, trainer_user_id: "trainer" }, expect.any(Object));
    expect(retry).toBeEnabled();
  } else {
    expect(screen.queryByLabelText("Calendar file (.ics)")).toBeNull();
    expect(api.post).not.toHaveBeenCalled();
  }
  const inventoryCalls = () => api.get.mock.calls.filter(([url]) => url === removablePath);
  const scope = expect.objectContaining({ _expectedUser: "trainer", _expectedBarn: "barn" });
  expect(inventoryCalls()).toEqual([[removablePath, scope]]);
  unavailable = false;
  await act(async () => fireEvent.click(retry));
  expect(inventoryCalls()).toEqual([[removablePath, scope], [removablePath, scope]]);

  if (outcome === "recovered") {
    const currentChooser = screen.getByRole("region", { name: chooserName });
    const choice = within(currentChooser).getByRole("group", { name: /Private calendar.*connection-1/ });
    expect(within(choice).getByRole("button", { name: "Disconnect" })).toBeEnabled();
    expect(within(currentChooser).queryByRole("button", { name: retryName })).toBeNull();
  } else {
    expect(screen.queryByRole("region", { name: chooserName })).toBeNull();
    expect(screen.queryByRole("button", { name: "Disconnect" })).toBeNull();
    expect(screen.queryByText(retained.id, { exact: false })).toBeNull();
  }
  expect(screen.queryByLabelText("Private calendar link")).toBeNull();
  expect(screen.queryByText(/fictional-marker|Tess Manager|Last fetch succeeded/)).toBeNull();
  if (!fileEnabled) expect(screen.queryByText("Lesson with Avery")).toBeNull();
  expect(api.get.mock.calls.some(([url]) => url === path)).toBe(false);
  expect(api.delete).not.toHaveBeenCalled();
});

test("the retained chooser hides stale choices when removal authority changes before confirmation", async () => {
  availability = retentionOnly;
  removable = [retained];
  const get = api.get.getMockImplementation();
  let revoked = false;
  api.get.mockImplementation(async (url, ...args) => {
    if (url === removablePath && revoked) throw { response: { status: 403 } };
    return get(url, ...args);
  });
  api.delete.mockImplementation(async () => {
    revoked = true;
    throw { response: { status: 404, data: { detail: `${secret} ${own.supplier_name} ${row.title}` } } };
  });
  openPage();
  fireEvent.click(await screen.findByRole("button", { name: "Disconnect" }));
  fireEvent.click(button("Confirm Disconnect"));
  expect(await screen.findByText(/no longer available|could not (?:be )?(?:disconnect|remove)/i)).toBeInTheDocument();
  await waitFor(() => expect(screen.queryByRole("group", { name: /connection-1/ })).toBeNull());
  expect(api.delete).toHaveBeenCalledWith(path + "/" + retained.id, expect.any(Object));
  expect(api.get.mock.calls.filter(([url]) => url === removablePath)).toHaveLength(2);
  expect(screen.queryByRole("button", { name: /retry connection list/i })).toBeNull();
  expect(screen.queryByText(/fictional-marker|Tess Manager|Lesson with Avery|link disconnected/i)).toBeNull();
});

test.each([
  ["barn", { id: "trainer", role: "trainer", barn_id: "elsewhere" }],
  ["identity", { id: "other-trainer", role: "trainer", barn_id: "barn" }],
])("a pending retained disconnect cannot report or refresh after a change of %s", async (_change, user) => {
  availability = retentionOnly;
  removable = [retained];
  let finish;
  api.delete.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  const { rerender } = openPage();
  fireEvent.click(await screen.findByRole("button", { name: "Disconnect" }));
  fireEvent.click(button("Confirm Disconnect"));
  await waitFor(() => expect(api.delete).toHaveBeenCalledTimes(1));

  useAuth.mockReturnValue({ user });
  removable = [{ ...retained, id: "new-workspace-link" }];
  rerender(<MemoryRouter><Lessons /></MemoryRouter>);
  expect(await screen.findByRole("group", { name: /new-workspace-link/ })).toBeInTheDocument();
  await act(async () => finish({ data: { disconnected: true } }));
  expect(screen.queryByText(/connection-1|link disconnected/i)).toBeNull();
  expect(api.get.mock.calls.filter(([url]) => url === removablePath)).toHaveLength(2);
});

test("preview fetches on click; confirm sends only explicitly selected importable rows with the receipt", async () => {
  api.post.mockImplementation(async url => {
    if (url.endsWith("/preview")) return { data: { participant_options: participantOptions, receipt: "signed-receipt", barn_timezone: "America/Chicago", rows: [
      row, { ...row, key: "other", title: "Already here", status: "already_here" },
      { key: "ev02", kind: "past_training", status: "needs_choice", title: "Training ride", reasons: ["Pick a horse."] },
    ], problems: [] } };
    return { data: { counts: { created: 1 }, results: [{ key: "ev02", status: "created" }] } };
  });
  openPage(); await panel();
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(button("Preview"));
  await screen.findByText("Lesson with Avery");
  expect(api.post).toHaveBeenCalledWith(path + "/connection-1/preview", {}, expect.any(Object));
  expect(button("Confirm Import")).toBeDisabled();
  expect(screen.queryByRole("checkbox", { name: "Import Already here" })).toBeNull();
  fireEvent.change(screen.getByLabelText("Horse for Training ride"), { target: { value: "h1" } });
  fireEvent.click(screen.getByRole("checkbox", { name: "Import Training ride" }));
  fireEvent.click(button("Confirm Import"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(path + "/connection-1/commit",
    { receipt: "signed-receipt", rows: [{ key: "ev02", horse_id: "h1", reviewed_match: { rider_id: null, horse_id: null, start: null } }] }, expect.any(Object)));
  expect(await screen.findByText(/1 imported/)).toBeInTheDocument();
});

test("a changed feed clears its receipt and selected rows and asks for another preview", async () => {
  api.post.mockResolvedValueOnce({ data: { participant_options: participantOptions, receipt: "will-expire", rows: [row] } })
    .mockRejectedValueOnce({ response: { status: 409, data: { detail: secret } } });
  openPage(); await panel();
  fireEvent.click(button("Preview"));
  fireEvent.click(await screen.findByRole("checkbox", { name: "Import Lesson with Avery" }));
  fireEvent.click(button("Confirm Import"));
  expect(await screen.findByText(/preview again/i)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Confirm Import" })).toBeNull();
  expect(document.body).not.toHaveTextContent("fictional-marker");
});

test("a failed replacement clears the credential and renders only safe errors and retry instructions", async () => {
  api.put.mockRejectedValue({ response: { status: 429, data: { detail: secret } }, message: secret });
  openPage(); await panel();
  fireEvent.click(button("Replace Link"));
  const field = screen.getByLabelText("Replacement calendar link");
  fireEvent.change(field, { target: { value: secret } });
  fireEvent.click(button("Save Replacement"));
  expect(await screen.findByText(/try again later/i)).toBeInTheDocument();
  expect(api.put).toHaveBeenCalledWith(path + "/connection-1", { url: secret }, expect.any(Object));
  expect(screen.getByLabelText("Replacement calendar link")).toHaveValue("");
  expect(document.body).not.toHaveTextContent("fictional-marker");
});

test("a preview returned after switching barns cannot appear in the next workspace", async () => {
  let resolvePreview;
  api.post.mockImplementation(() => new Promise(resolve => { resolvePreview = resolve; }));
  const { rerender } = openPage(); await panel();
  fireEvent.click(button("Preview"));
  useAuth.mockReturnValue({ user: { id: "trainer", role: "trainer", barn_id: "elsewhere" } });
  listing = { can_supply: true, connections: [{ ...own, supplier_name: "New barn supplier" }] };
  rerender(<MemoryRouter><Lessons /></MemoryRouter>);
  await panel();
  expect(await screen.findByText(/New barn supplier/)).toBeInTheDocument();
  await act(async () => resolvePreview({ data: { participant_options: participantOptions, receipt: "old", rows: [row] } }));
  expect(screen.queryByText("Lesson with Avery")).toBeNull();
  expect(screen.queryByRole("button", { name: "Confirm Import" })).toBeNull();
});

test("a partial import pairs same-title results with the reviewed date, time and offset by event key", async () => {
  const first = { ...row, start: "2026-11-01T01:30:00-05:00" };
  const second = { ...row, key: "ev02", start: "2026-11-01T01:30:00-06:00" };
  let authorize;
  const reauthorization = new Promise(resolve => { authorize = resolve; });
  api.post.mockResolvedValueOnce({ data: { participant_options: participantOptions, receipt: "reviewed", rows: [first, second] } })
    .mockImplementationOnce(async () => {
      listing = reauthorization;
      return { data: { results: [{ key: second.key, status: "refused", detail: secret }, { key: first.key, status: "created" }] } };
    });
  openPage(); await panel();
  fireEvent.click(button("Preview"));
  for (const pick of await screen.findAllByRole("checkbox", { name: "Import Lesson with Avery" })) fireEvent.click(pick);
  fireEvent.click(button("Confirm Import"));
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === path)).toHaveLength(3));
  expect(screen.queryByRole("list", { name: "Import results" })).toBeNull();
  expect(screen.queryByText(/Lesson with Avery|2026-11-01|\d+ imported/)).toBeNull();
  await act(async () => authorize({ can_supply: true, connections: [own] }));
  const items = within(await screen.findByRole("list", { name: "Import results" })).getAllByRole("listitem");
  expect(items).toHaveLength(2);
  for (const [status, offset] of [["Imported", /[-−]05:00/], ["Refused", /[-−]06:00/]]) {
    const item = items.find(result => result.textContent.includes(status));
    expect(item).toHaveTextContent("Lesson with Avery");
    expect(item).toHaveTextContent(/2026-11-01.*01:30/);
    expect(item).toHaveTextContent(offset);
  }
  expect(document.body).not.toHaveTextContent("fictional-marker");
});

test("only a supplier with a fresh preview receipt can confirm an import", async () => {
  api.post.mockResolvedValueOnce({ data: { participant_options: participantOptions, rows: [row] } });
  openPage(); await panel();
  fireEvent.click(button("Preview"));
  expect(await screen.findByText(/preview could not be confirmed/i)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Confirm Import" })).toBeNull();
});


test("a refresh that no longer grants use withholds even a successfully fetched preview", async () => {
  api.post.mockImplementation(async () => {
    listing = { can_supply: true, connections: [{ ...own, can_use: "false" }] };
    return { data: { participant_options: participantOptions, receipt: "previous-authority", rows: [row] } };
  });
  openPage(); await panel();
  fireEvent.click(button("Preview"));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Preview" })).toBeNull());
  expect(screen.queryByText("Lesson with Avery")).toBeNull();
  expect(screen.queryByRole("button", { name: "Confirm Import" })).toBeNull();
});

test("a disabled calendar importer renders neither source and makes no connection-list request", async () => {
  availability = null;
  openPage();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/calendar-import/availability", expect.any(Object)));
  await act(async () => {});
  expect(screen.queryByRole("region", { name: "Calendar import" })).toBeNull();
  expect(api.get.mock.calls.some(([url]) => url === path || url === removablePath)).toBe(false);
});

test.each([{}, { disconnect_only: true }])("file import uses the existing C1/C2 endpoints with availability %j", async retention => {
  availability = { file_import: true, private_links: false, can_supply: true, ...retention };
  const ics = "BEGIN:VCALENDAR\r\nEND:VCALENDAR";
  api.post.mockResolvedValueOnce({ data: { participant_options: participantOptions, rows: [row], problems: [], barn_timezone: "America/Chicago" } })
    .mockResolvedValueOnce({ data: { results: [{ key: row.key, status: "created" }] } });
  openPage();
  const field = await screen.findByLabelText("Calendar file (.ics)");
  expect(screen.queryByRole("button", { name: "Private Link" })).toBeNull();
  expect(screen.queryByLabelText("Private calendar link")).toBeNull();
  expect(button("Preview File")).toBeDisabled();
  fireEvent.change(field, { target: { files: [new File([ics], "lessons.ics", { type: "text/calendar" })] } });
  fireEvent.click(button("Preview File"));
  fireEvent.click(await screen.findByRole("checkbox", { name: "Import Lesson with Avery" }));
  expect(api.post).toHaveBeenCalledWith("/calendar-import/preview", { ics, trainer_user_id: "trainer" }, expect.any(Object));
  fireEvent.click(button("Confirm Import"));
  expect(await screen.findByText(/1 imported/)).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledWith("/calendar-import/commit", { ics, trainer_user_id: "trainer", rows: [{ key: row.key, rider_id: "r1", horse_id: null, reviewed_match: { rider_id: "r1", horse_id: null, start: row.start } }] }, expect.any(Object));
  expect(api.get.mock.calls.some(([url]) => url === path)).toBe(false);
});

test("changing the selected file discards the prior preview and its row selections", async () => {
  const other = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR";
  api.post.mockResolvedValue({ data: { participant_options: participantOptions, rows: [row] } });
  openPage(); const input = await screen.findByLabelText("Calendar file (.ics)");
  fireEvent.change(input, { target: { files: [new File(["calendar"], "first.ics")] } });
  fireEvent.click(button("Preview File"));
  fireEvent.click(await screen.findByRole("checkbox", { name: "Import Lesson with Avery" }));
  fireEvent.change(input, { target: { files: [new File([other], "next.ics")] } });
  expect(screen.queryByRole("button", { name: "Confirm Import" })).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("management must choose the file's trainer; switching to Private Link discards the file review", async () => {
  setUser("barn_manager");
  api.post.mockResolvedValue({ data: { participant_options: participantOptions, rows: [row] } });
  openPage(); const input = await screen.findByLabelText("Calendar file (.ics)");
  fireEvent.change(input, { target: { files: [new File(["calendar"], "lesson.ics")] } });
  expect(button("Preview File")).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Trainer for this file"), { target: { value: "trainer" } });
  fireEvent.click(button("Preview File"));
  await screen.findByRole("checkbox", { name: "Import Lesson with Avery" });
  fireEvent.click(button("Private Link"));
  await screen.findByLabelText("Private calendar link");
  expect(screen.queryByText("Lesson with Avery")).toBeNull();
  fireEvent.click(button("File"));
  expect(screen.getByLabelText("Calendar file (.ics)").files).toHaveLength(0);
  expect(screen.queryByRole("button", { name: "Confirm Import" })).toBeNull();
});

test.each(["file", "link"])("a %s preview allows switching sources and cannot restore its event details", async source => {
  let finish;
  api.post.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  const file = source === "file";
  openPage();
  if (file) {
    fireEvent.change(await screen.findByLabelText("Calendar file (.ics)"), { target: { files: [new File(["calendar"], "lesson.ics")] } });
    fireEvent.click(button("Preview File"));
  } else {
    await panel();
    fireEvent.click(button("Preview"));
  }
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  fireEvent.click(button(file ? "Private Link" : "File"));
  await screen.findByLabelText(file ? "Private calendar link" : "Calendar file (.ics)");
  await act(async () => finish({ data: { participant_options: participantOptions, receipt: "signed", rows: [row] } }));
  expect(screen.queryByText("Lesson with Avery")).toBeNull();
});


test("the trainer selector follows the active barn's authority when the home role differs", async () => {
  setUser("trainer");
  availability = { file_import: true, private_links: true, can_supply: true, can_select_trainer: true };
  openPage();
  expect(await screen.findByLabelText("Trainer for this file")).toBeInTheDocument();
  await panel();
  expect(screen.getByLabelText("Trainer for this calendar")).toBeInTheDocument();
});


test("a calendar file over 5 MB is refused before opening the file or sending it", async () => {
  const reader = jest.spyOn(FileReader.prototype, "readAsText");
  try {
    openPage();
    const field = await screen.findByLabelText("Calendar file (.ics)");
    const file = new File(["fixture"], "calendar.ics");
    Object.defineProperty(file, "size", { value: 5000001 });
    fireEvent.change(field, { target: { files: [file] } });
    expect(await screen.findByText(/5 MB or less/)).toBeInTheDocument();
    expect(button("Preview File")).toBeDisabled();
    expect(reader).not.toHaveBeenCalled();
    expect(api.post).not.toHaveBeenCalled();
    const withinLimit = new File(["valid fixture"], "within.ics");
    Object.defineProperty(withinLimit, "size", { value: 5000000 });
    fireEvent.change(field, { target: { files: [withinLimit] } });
    expect(button("Preview File")).toBeEnabled();
    expect(screen.queryByText(/5 MB or less/)).toBeNull();
  } finally {
    reader.mockRestore();
  }
});

test.each(["file", "link"])("a pending %s confirmation keeps a completion signal across a source switch", async source => {
  let confirm;
  api.post.mockResolvedValueOnce({ data: { participant_options: participantOptions, receipt: "signed", rows: [row] } })
    .mockImplementationOnce(() => new Promise(resolve => { confirm = resolve; }));
  const file = source === "file";
  openPage();
  if (file) {
    fireEvent.change(await screen.findByLabelText("Calendar file (.ics)"), { target: { files: [new File(["calendar"], "session.ics")] } });
    fireEvent.click(button("Preview File"));
  } else {
    await panel();
    fireEvent.click(button("Preview"));
  }
  fireEvent.click(await screen.findByRole("checkbox", { name: "Import Lesson with Avery" }));
  fireEvent.click(button("Confirm Import"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  const loads = api.get.mock.calls.filter(([url]) => url === "/lessons").length;
  const otherSource = file ? "Private Link" : "File";
  const otherField = file ? "Private calendar link" : "Calendar file (.ics)";
  const stays = button(otherSource).disabled;
  if (!stays) {
    fireEvent.click(button(otherSource));
    await screen.findByLabelText(otherField);
  }
  await act(async () => confirm({ data: { results: [{ key: row.key, status: "created" }] } }));
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === "/lessons")).toHaveLength(loads + 1));
  expect(await screen.findByText(/1 imported|import (?:complete|finished|confirmed)/i)).toBeInTheDocument();
  if (stays) {
    await waitFor(() => expect(button(otherSource)).toBeEnabled());
    fireEvent.click(button(otherSource));
    await screen.findByLabelText(otherField);
  }
  expect(screen.queryByRole("list", { name: "Import results" })).toBeNull();
  expect(screen.queryByText(/Lesson with Avery/)).toBeNull();
});

test.each(["lesson", "past_training"])("a cleared required %s match can be chosen again without another preview", async kind => {
  const event = kind === "lesson" ? row : { ...row, kind, horse_id: "h1", rider_id: undefined };
  api.post.mockResolvedValue({ data: { participant_options: participantOptions, receipt: "reviewed", rows: [event] } });
  openPage(); await panel(); fireEvent.click(button("Preview"));
  const check = await screen.findByRole("checkbox", { name: "Import Lesson with Avery" });
  fireEvent.click(check);
  const label = (kind === "lesson" ? "Rider" : "Horse") + " for Lesson with Avery";
  fireEvent.change(screen.getByLabelText(label), { target: { value: "" } });
  expect(check).toBeDisabled();
  fireEvent.change(screen.getByLabelText(label), { target: { value: kind === "lesson" ? "r1" : "h1" } });
  expect(check).toBeEnabled();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("the selected row contains its reviewed auto-match and time separately from deliberate choices", async () => {
  const matched = { ...row, horses: [{ id: "h1", name: "Juniper" }] };
  const training = { ...row, key: "training", kind: "past_training", title: "Comet workout", rider_id: undefined, horse_id: "h1" };
  const ambiguous = { ...row, key: "ambiguous", title: "Barn lesson", horses: [{ id: "h1" }, { id: "h2" }] };
  api.post.mockResolvedValueOnce({ data: { participant_options: participantOptions, receipt: "signed", rows: [matched, training, ambiguous] } })
    .mockResolvedValueOnce({ data: { results: [] } });
  openPage(); await panel(); fireEvent.click(button("Preview"));
  fireEvent.click(await screen.findByRole("checkbox", { name: "Import Lesson with Avery" }));
  fireEvent.change(screen.getByLabelText("Lesson horse for Lesson with Avery (optional)"), { target: { value: "" } });
  fireEvent.change(screen.getByLabelText("Rider for Lesson with Avery"), { target: { value: "r2" } });
  for (const title of ["Comet workout", "Barn lesson"]) fireEvent.click(screen.getByRole("checkbox", { name: "Import " + title }));
  fireEvent.click(button("Confirm Import"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(path + "/connection-1/commit", { receipt: "signed", rows: [
    { key: row.key, rider_id: "r2", horse_id: null, reviewed_match: { rider_id: "r1", horse_id: "h1", start: row.start } },
    { key: "training", horse_id: "h1", reviewed_match: { rider_id: null, horse_id: "h1", start: row.start } },
    { key: "ambiguous", rider_id: "r1", horse_id: null, reviewed_match: { rider_id: "r1", horse_id: null, start: row.start } },
  ] }, expect.any(Object)));
});

test.each(["file", "link"])("a failed %s confirmation refreshes possible partial writes for the same barn", async source => {
  api.post.mockResolvedValueOnce({ data: { participant_options: participantOptions, receipt: "signed", rows: [row] } })
    .mockRejectedValueOnce({ response: { status: 500 } });
  openPage();
  if (source === "file") {
    fireEvent.change(await screen.findByLabelText("Calendar file (.ics)"), { target: { files: [new File(["test"], "a.ics")] } });
    fireEvent.click(button("Preview File"));
  } else { await panel(); fireEvent.click(button("Preview")); }
  fireEvent.click(await screen.findByRole("checkbox", { name: "Import Lesson with Avery" }));
  const loads = api.get.mock.calls.filter(([url]) => url === "/lessons").length;
  fireEvent.click(button("Confirm Import"));
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === "/lessons")).toHaveLength(loads + 1));
});

const partialGuidance = /may have (?:been )?(?:saved|imported)/i;

test("a completed private confirmation with only a skipped row gives neutral feedback after the link disappears", async () => {
  api.post.mockResolvedValueOnce({ data: { participant_options: participantOptions, receipt: "signed", rows: [row] } })
    .mockImplementationOnce(async () => {
      listing = { can_supply: true, connections: [] };
      return { data: { results: [{ key: row.key, status: "skipped" }] } };
    });
  openPage(); await panel();
  fireEvent.click(button("Preview"));
  fireEvent.click(await screen.findByRole("checkbox", { name: `Import ${row.title}` }));
  fireEvent.click(button("Confirm Import"));
  await waitFor(() => expect(button("File")).toBeEnabled());
  expect(screen.queryByRole("button", { name: "Preview" })).toBeNull();

  const region = screen.getByRole("region", { name: "Calendar import" });
  const acknowledgment = await within(region).findByText(/(?:request|confirmation|import) (?:has |is )?(?:completed|finished|complete)/i);
  expect(acknowledgment).toHaveAttribute("role", "status");
  expect(acknowledgment).toHaveTextContent("Lessons");
  expect(acknowledgment).toHaveTextContent("Training Sessions");
  expect(acknowledgment).not.toHaveTextContent(/\b(?:created|imported|saved)\b/i);
  expect(region).not.toHaveTextContent(/Lesson with Avery|2026-11-23|Tess Manager|connection-1|\b\d+ (?:not )?(?:imported|skipped|created|saved|rows?|events?)/i);
  expect(region).not.toHaveTextContent(partialGuidance);
  expect(region).not.toHaveTextContent(/could not be confirmed/i);
  expect(within(region).queryByRole("list", { name: "Import results" })).toBeNull();
});

test.each([
  ["another barn", { id: "trainer", role: "trainer", barn_id: "new" }],
  ["another account", { id: "another-trainer", role: "trainer", barn_id: "barn" }],
  ["sign-out", null],
])("uncertain private confirmation survives a missing link and clears on %s", async (_change, user) => {
  api.post.mockResolvedValueOnce({ data: { participant_options: participantOptions, receipt: "signed", rows: [row] } })
    .mockImplementationOnce(async () => {
      listing = Object.assign(new Error(), { response: { status: 404 } });
      throw { response: { status: 404, data: { detail: { code: "calendar_link_not_found" } } } };
    });
  const { rerender } = openPage();
  await panel();
  fireEvent.click(button("Preview"));
  fireEvent.click(await screen.findByRole("checkbox", { name: "Import Lesson with Avery" }));
  fireEvent.click(button("Confirm Import"));
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === path)).toHaveLength(3));
  const guidance = await screen.findByText(partialGuidance);
  expect(guidance).toHaveTextContent("Lessons");
  expect(guidance).toHaveTextContent("Training Sessions");
  expect(screen.queryByText(/Lesson with Avery|\d+ imported/)).toBeNull();
  expect(screen.queryByRole("list", { name: "Import results" })).toBeNull();
  await waitFor(() => expect(button("File")).toBeEnabled());
  fireEvent.click(button("File"));
  expect(await screen.findByLabelText("Calendar file (.ics)")).toBeInTheDocument();
  expect(screen.getByText(partialGuidance)).toBeInTheDocument();
  fireEvent.click(button("Private Link"));
  expect(screen.getByText(partialGuidance)).toBeInTheDocument();

  useAuth.mockReturnValue({ user });
  if (!user) availability = null;
  rerender(<MemoryRouter><Lessons /></MemoryRouter>);
  expect(screen.queryByText(partialGuidance)).toBeNull();
});

test.each(["file", "link"])("a failed %s confirmation from the old barn cannot refresh or report in the new barn", async source => {
  let fail;
  api.post.mockResolvedValueOnce({ data: { participant_options: participantOptions, receipt: "signed", rows: [row] } })
    .mockImplementationOnce(() => new Promise((_, reject) => { fail = reject; }));
  const { rerender } = openPage();
  if (source === "file") {
    fireEvent.change(await screen.findByLabelText("Calendar file (.ics)"), { target: { files: [new File(["test"], "a.ics")] } });
    fireEvent.click(button("Preview File"));
  } else { await panel(); fireEvent.click(button("Preview")); }
  fireEvent.click(await screen.findByRole("checkbox", { name: "Import Lesson with Avery" })); fireEvent.click(button("Confirm Import"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  useAuth.mockReturnValue({ user: { id: "trainer", role: "trainer", barn_id: "new" } });
  rerender(<MemoryRouter><Lessons /></MemoryRouter>);
  await screen.findByLabelText("Calendar file (.ics)");
  const loads = api.get.mock.calls.filter(([url]) => url === "/lessons").length;
  await act(async () => fail({ response: { status: 500 } }));
  expect(api.get.mock.calls.filter(([url]) => url === "/lessons")).toHaveLength(loads);
  expect(screen.queryByText(/import could not be confirmed/i)).toBeNull();
  expect(screen.queryByText(partialGuidance)).toBeNull();
});

test("a temporary list failure keeps a safe action status and a metadata-only retry; a subsequent refusal clears them", async () => {
  api.put.mockImplementation(async () => {
    listing = Object.assign(new Error(secret), { response: { status: 503 } });
    return { data: own };
  });
  openPage(); await panel(); fireEvent.click(button("Replace Link"));
  fireEvent.change(screen.getByLabelText("Replacement calendar link"), { target: { value: secret } });
  fireEvent.click(button("Save Replacement"));
  expect(await screen.findByRole("button", { name: "Retry Connection List" })).toBeInTheDocument();
  expect(screen.getByText("Calendar link saved.")).toBeInTheDocument();
  expect(screen.queryByLabelText("Private calendar link")).toBeNull();
  expect(screen.queryByText(/Tess Manager/)).toBeNull();
  expect(document.body).not.toHaveTextContent("fictional-marker");
  listing = Object.assign(new Error(secret), { response: { status: 403 } });
  fireEvent.click(button("Retry Connection List"));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Retry Connection List" })).toBeNull());
  expect(screen.queryByRole("region", { name: "Private calendar links" })).toBeNull();
  expect(screen.queryByText("Calendar link saved.")).toBeNull();
  expect(api.put).toHaveBeenCalledTimes(1);
});

test("recovering the connection list restores only a still-authorized supplier's pending preview", async () => {
  let rejectRefresh;
  const refresh = new Promise((_, reject) => { rejectRefresh = reject; });
  api.post.mockImplementation(async () => {
    listing = refresh;
    return { data: { participant_options: participantOptions, receipt: "signed", rows: [row] } };
  });
  openPage(); await panel(); fireEvent.click(button("Preview"));
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === path)).toHaveLength(2));
  expect(screen.queryByText("Lesson with Avery")).toBeNull();
  expect(screen.queryByRole("button", { name: "Confirm Import" })).toBeNull();
  await act(async () => rejectRefresh({ response: { status: 502 } }));
  await screen.findByRole("button", { name: "Retry Connection List" });
  expect(screen.queryByText("Lesson with Avery")).toBeNull();
  listing = { can_supply: true, connections: [own] };
  fireEvent.click(button("Retry Connection List"));
  expect(await screen.findByText("Lesson with Avery")).toBeInTheDocument();
  fireEvent.click(button("File"));
  await panel();
  expect(screen.queryByText("Lesson with Avery")).toBeNull();
  expect(screen.queryByRole("button", { name: "Confirm Import" })).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
});


test("a temporary list failure after commit shows only counts until authority for detailed results is confirmed", async () => {
  let rejectRefresh;
  const refresh = new Promise((_, reject) => { rejectRefresh = reject; });
  api.post.mockResolvedValueOnce({ data: { participant_options: participantOptions, receipt: "signed", rows: [row] } }).mockImplementationOnce(async () => {
    listing = refresh;
    return { data: { results: [{ key: row.key, status: "created" }] } };
  });
  openPage(); await panel(); fireEvent.click(button("Preview"));
  const selection = await screen.findByRole("checkbox", { name: "Import Lesson with Avery" });
  await waitFor(() => expect(selection).toBeEnabled());
  fireEvent.click(selection); fireEvent.click(button("Confirm Import"));
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === path)).toHaveLength(3));
  expect(screen.queryByRole("list", { name: "Import results" })).toBeNull();
  expect(screen.queryByText(/Lesson with Avery/)).toBeNull();
  await act(async () => rejectRefresh({ response: { status: 500 } }));
  await screen.findByRole("button", { name: "Retry Connection List" });
  expect(screen.getByText(/1 imported/)).toBeInTheDocument();
  expect(screen.queryByText(/Lesson with Avery/)).toBeNull();
  listing = { can_supply: true, connections: [{ ...own, can_use: false }] };
  fireEvent.click(button("Retry Connection List"));
  await screen.findByRole("button", { name: "Disconnect" });
  expect(screen.queryByRole("list", { name: "Import results" })).toBeNull();
  expect(screen.queryByText(/Lesson with Avery|2026-11-23|\d+ imported/)).toBeNull();
});

test("switching to File clears an authorized private import result", async () => {
  api.post.mockResolvedValueOnce({ data: { participant_options: participantOptions, receipt: "signed", rows: [row] } })
    .mockResolvedValueOnce({ data: { results: [{ key: row.key, status: "created" }] } });
  openPage(); await panel(); fireEvent.click(button("Preview"));
  const selection = await screen.findByRole("checkbox", { name: "Import Lesson with Avery" });
  await waitFor(() => expect(selection).toBeEnabled());
  fireEvent.click(selection);
  fireEvent.click(button("Confirm Import"));
  const result = await screen.findByRole("list", { name: "Import results" });
  expect(result).toHaveTextContent("Lesson with Avery");
  await waitFor(() => expect(button("File")).toBeEnabled());
  fireEvent.click(button("File"));
  await panel();
  expect(screen.queryByRole("list", { name: "Import results" })).toBeNull();
  expect(screen.queryByText(/Lesson with Avery|1 imported/)).toBeNull();
});
