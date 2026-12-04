import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { api } from "../lib/api";
import CalendarImport from "./CalendarImport";
import CalendarImportPreview from "./CalendarImportPreview";
import CalendarLinks from "./CalendarLinks";

jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), delete: jest.fn() },
  fmtDateTime: value => value,
}));

const scope = { capture: () => () => true, requestConfig: { _expectedBarn: "barn" } };
const connectionsPath = "/calendar-import/connections";
const optionsPath = "/calendar-import/trainer-options";
const riders = [{ id: "rider-a", full_name: "Casey Lane" }, { id: "rider-b", full_name: "Casey Lane" }];
const horses = [{ id: "horse-a", name: "Clover" }, { id: "horse-b", name: "Clover" }];
const lesson = { key: "lesson", kind: "lesson", title: "Morning lesson", start: "2099-01-05T09:00:00-06:00" };
const training = { key: "training", kind: "past_training", title: "Schooling", start: "2025-03-01T09:00:00-06:00" };

function review(...rows) {
  return { barn_timezone: "America/Chicago", rows };
}

function optionsFor(label) {
  const options = within(screen.getByLabelText(label)).getAllByRole("option").filter(option => option.value);
  return Object.fromEntries(options.map(option => [option.value, option.textContent]));
}

beforeEach(() => jest.resetAllMocks());

test.each([
  { event: lesson, label: "Rider", field: "rider_id", people: riders },
  { event: training, label: "Horse", field: "horse_id", people: horses },
])("only an occupied, unstamped $event.kind can be confirmed with a different participant", ({ event, label, field, people }) => {
  const [matched, alternative] = people;
  const confirm = jest.fn();
  const occupied = { ...event, status: "already_here", [field]: matched.id, can_choose_another_participant: true };
  const stamped = { ...occupied, key: "stamped", title: "Imported event", can_choose_another_participant: false };
  render(<CalendarImportPreview preview={review(occupied, stamped)} riders={riders} horses={horses} onConfirm={confirm} />);

  const picker = screen.getByLabelText(`${label} for ${event.title}`);
  const check = screen.getByRole("checkbox", { name: `Import ${event.title}` });
  const submit = screen.getByRole("button", { name: "Confirm import" });
  expect(check).toBeDisabled();
  expect(screen.queryByLabelText(`${label} for Imported event`)).toBeNull();
  expect(screen.queryByRole("checkbox", { name: "Import Imported event" })).toBeNull();

  fireEvent.change(picker, { target: { value: alternative.id } });
  fireEvent.click(check);
  expect(submit).toBeEnabled();
  fireEvent.change(picker, { target: { value: matched.id } });
  expect(check).toBeDisabled();
  expect(check).not.toBeChecked();
  expect(submit).toBeDisabled();

  fireEvent.change(picker, { target: { value: alternative.id } });
  fireEvent.click(check);
  fireEvent.click(submit);
  expect(confirm).toHaveBeenCalledWith([expect.objectContaining({
    key: event.key,
    [field]: alternative.id,
    reviewed_match: {
      start: event.start,
      rider_id: field === "rider_id" ? matched.id : null,
      horse_id: field === "horse_id" ? matched.id : null,
    },
  })]);
});

test.each([
  ["exact names", "Casey Lane", "Casey Lane"],
  ["canonically equivalent names", "José", "Jose\u0301"],
])("same-name rider and horse options show distinct labels and keep their selected IDs (%s)", (_case, first, second) => {
  const sameNameRiders = [{ id: "rider-a", full_name: first }, { id: "rider-b", full_name: second }];
  const confirm = jest.fn();
  const preview = review({ ...lesson, status: "needs_choice" }, { ...training, status: "needs_choice" });
  const show = (people, mounts) => (
    <CalendarImportPreview preview={preview} riders={people} horses={mounts} onConfirm={confirm} />
  );
  const { rerender } = render(show(sameNameRiders, horses));
  const labels = ["Rider for Morning lesson", "Lesson horse for Morning lesson (optional)", "Horse for Schooling"];
  const byPicker = labels.map(optionsFor);
  expect(byPicker[0]).toEqual({ "rider-a": `${first} · rider-a`, "rider-b": `${second} · rider-b` });
  for (const options of byPicker) {
    expect(Object.keys(options)).toHaveLength(2);
    expect(new Set(Object.values(options)).size).toBe(2);
  }
  rerender(show([...sameNameRiders].reverse(), [...horses].reverse()));
  expect(labels.map(optionsFor)).toEqual(byPicker);

  fireEvent.change(screen.getByLabelText(labels[0]), { target: { value: "rider-b" } });
  fireEvent.change(screen.getByLabelText(labels[1]), { target: { value: "horse-b" } });
  fireEvent.change(screen.getByLabelText(labels[2]), { target: { value: "horse-a" } });
  fireEvent.click(screen.getByRole("checkbox", { name: "Import Morning lesson" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Import Schooling" }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm import" }));
  expect(confirm).toHaveBeenCalledWith([
    expect.objectContaining({ key: "lesson", rider_id: "rider-b", horse_id: "horse-b" }),
    expect.objectContaining({ key: "training", horse_id: "horse-a" }),
  ]);
});

test("the two fall-back occurrences show their different UTC offsets", () => {
  render(<CalendarImportPreview preview={review(
    { ...lesson, title: "First occurrence", status: "ready", start: "2026-11-01T01:30:00-05:00" },
    { ...lesson, key: "second", title: "Second occurrence", status: "ready", start: "2026-11-01T01:30:00-06:00" },
  )} riders={riders} horses={horses} />);
  const [first, second] = screen.getAllByRole("listitem");
  expect(first).toHaveTextContent(/01:30.*[-−]05:00/);
  expect(second).toHaveTextContent(/01:30.*[-−]06:00/);
});

test("a manager can choose either same-name trainer using the calendar options in both modes", async () => {
  const trainers = [{ id: "at-home", full_name: "Robin Vale" }, { id: "visiting", full_name: "Robin Vale" }];
  api.get.mockImplementation(path => Promise.resolve({ data: {
    "/calendar-import/availability": { file_import: true, private_links: true, can_supply: true, can_select_trainer: true },
    [optionsPath]: { trainers },
    [connectionsPath]: { connections: [], can_supply: true },
  }[path] }));
  api.post.mockResolvedValue({ data: review() });
  render(<CalendarImport scope={scope} user={{ id: "manager" }} staff={[]} riders={riders} horses={horses} />);

  const fileLabel = "Trainer for this file";
  const optionA = await screen.findAllByRole("option", { name: /Robin Vale/ });
  expect(optionA).toHaveLength(2);
  const fileOptions = optionsFor(fileLabel);
  expect(fileOptions["at-home"]).not.toBe(fileOptions.visiting);
  fireEvent.change(screen.getByLabelText(fileLabel), { target: { value: "visiting" } });
  const file = new File(["BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n"], "ordinary.ics", { type: "text/calendar" });
  fireEvent.change(screen.getByLabelText("Calendar file (.ics)"), { target: { files: [file] } });
  fireEvent.click(screen.getByRole("button", { name: /Preview/ }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/calendar-import/preview",
    expect.objectContaining({ trainer_user_id: "visiting" }), scope.requestConfig));
  await screen.findByRole("heading", { name: "Review calendar events" });

  fireEvent.click(screen.getByRole("button", { name: "Private link" }));
  const linkPicker = await screen.findByLabelText("Trainer for this calendar");
  expect(optionsFor("Trainer for this calendar")).toEqual(fileOptions);
  api.post.mockResolvedValue({ data: { id: "saved-link", label: "Private calendar", trainer_user_id: "visiting" } });
  fireEvent.change(linkPicker, { target: { value: "visiting" } });
  fireEvent.change(screen.getByLabelText("Private calendar link"), { target: { value: "https://calendar.example.test/demo" } });
  fireEvent.click(screen.getByRole("button", { name: "Save link" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(connectionsPath,
    { trainer_user_id: "visiting", url: "https://calendar.example.test/demo" }, scope.requestConfig));
  expect(api.get).toHaveBeenCalledWith(optionsPath, scope.requestConfig);
  expect(api.get).not.toHaveBeenCalledWith("/staff-portal/staff-directory", expect.anything());
});

test("same-label connections keep distinct visible identities when previewing, replacing and disconnecting", async () => {
  const legacy = { id: "1234567890abcdef1234567890abcdef" };
  const newer = { id: "67890abcdef1234567890abcdef12345" };
  const summary = { label: "Private calendar", supplier_name: "Trainer", trainer_user_id: "trainer",
    can_use: true, can_disconnect: true, status: "saved" };
  const list = (...links) => ({ data: { can_supply: true, connections: links.map(link => ({ ...summary, ...link })) } });
  api.get.mockResolvedValue(list(legacy, newer));
  api.post.mockResolvedValue({ data: { ...review({ ...lesson, status: "ready", rider_id: "rider-a" }), receipt: "review-token" } });
  api.put.mockResolvedValue({ data: { ...summary, ...newer } });
  api.delete.mockResolvedValue({ data: { disconnected: true } });
  const path = id => `${connectionsPath}/${id}`;
  render(<CalendarLinks scope={scope} user={{ id: "trainer" }} staff={[]} riders={riders} horses={horses} />);

  await screen.findAllByRole("heading", { name: /Private calendar/ });
  const [firstHeading, secondHeading] = screen.getAllByRole("heading", { name: /Private calendar/ });
  const firstName = firstHeading.textContent;
  const secondName = secondHeading.textContent;
  expect(firstName).not.toBe(secondName);
  const buttonIn = (heading, name) => within(screen.getByRole("heading", { name: heading }).parentElement)
    .getByRole("button", { name });

  api.get.mockResolvedValue(list(newer, legacy));
  fireEvent.click(buttonIn(firstName, "Preview"));
  await screen.findByRole("heading", { name: "Review calendar events" });
  await waitFor(() => expect(buttonIn(firstName, "Preview")).toBeEnabled());
  expect(api.post).toHaveBeenCalledWith(`${path(legacy.id)}/preview`, {}, scope.requestConfig);
  fireEvent.click(screen.getByRole("checkbox", { name: "Import Morning lesson" }));
  api.post.mockResolvedValue({ data: { results: [{ key: "lesson", status: "created" }] } });
  fireEvent.click(buttonIn(firstName, "Confirm import"));
  await screen.findByText("1 imported. 0 not imported.");
  await waitFor(() => expect(buttonIn(secondName, "Replace link")).toBeEnabled());
  expect(api.post).toHaveBeenLastCalledWith(`${path(legacy.id)}/commit`,
    { receipt: "review-token", rows: [expect.objectContaining({ key: "lesson" })] }, scope.requestConfig);

  fireEvent.click(buttonIn(secondName, "Replace link"));
  const replacement = "https://calendar.example.test/replacement";
  fireEvent.change(screen.getByLabelText("Replacement calendar link"), { target: { value: replacement } });
  fireEvent.click(buttonIn(secondName, "Save replacement"));
  await screen.findByText(/Calendar link saved/i);
  await waitFor(() => expect(buttonIn(secondName, "Disconnect")).toBeEnabled());
  expect(api.put).toHaveBeenCalledWith(path(newer.id), { url: replacement }, scope.requestConfig);
  expect(screen.queryByText(replacement)).toBeNull();

  fireEvent.click(buttonIn(secondName, "Disconnect"));
  api.get.mockResolvedValue(list(legacy));
  fireEvent.click(buttonIn(secondName, "Confirm disconnect"));
  await waitFor(() => expect(screen.queryByRole("heading", { name: secondName })).toBeNull());
  expect(api.delete).toHaveBeenCalledWith(path(newer.id), scope.requestConfig);
  expect(screen.getByRole("heading", { name: firstName })).toBeInTheDocument();
});
