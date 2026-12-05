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

function participantOptions(people, mounts) {
  return {
    riders: people.map(({ id, full_name }) => ({ id, name: full_name })),
    horses: mounts.map(({ id, name }) => ({ id, name })),
  };
}

function review(...rows) {
  return { barn_timezone: "America/Chicago", rows, participant_options: participantOptions(riders, horses) };
}

function optionsFor(label) {
  const options = within(screen.getByLabelText(label)).getAllByRole("option").filter(option => option.value);
  return Object.fromEntries(options.map(option => [option.value, option.textContent]));
}

beforeEach(() => jest.resetAllMocks());

test.each([
  ["older preview", undefined],
  ["missing horse list", { riders: [{ id: "rider-a", name: "Casey Lane" }] }],
  ["missing inferred rider", participantOptions([], horses)],
  ["missing inferred lesson horse", participantOptions(riders, [])],
])("%s asks for a fresh preview before confirmation", (_case, options) => {
  const row = { ...lesson, status: "ready", rider_id: riders[0].id, horses: [horses[0]] };
  const confirm = jest.fn();
  const show = data => <CalendarImportPreview preview={data} riders={riders} horses={horses} onConfirm={confirm} />;
  const { rerender } = render(show(review(row)));
  fireEvent.click(screen.getByRole("checkbox", { name: "Import Morning lesson" }));
  expect(screen.getByRole("button", { name: "Confirm import" })).toBeEnabled();

  rerender(show({ ...review(row), participant_options: options }));
  expect(screen.getByRole("status")).toHaveTextContent(/preview.*again/i);
  const submit = screen.queryByRole("button", { name: "Confirm import" });
  if (submit) fireEvent.click(submit);
  expect(confirm).not.toHaveBeenCalled();
});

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
    <CalendarImportPreview preview={{ ...preview, participant_options: participantOptions(people, mounts) }}
      riders={people} horses={mounts} onConfirm={confirm} />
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

test("literal names colliding with generated rider labels stay distinct and keep their selected ID", () => {
  const people = [
    { id: "rider-a", full_name: "José" },
    { id: "rider-b", full_name: "Jose\u0301" },
    { id: "rider-c", full_name: "José · rider-a" },
    { id: "rider-d", full_name: "Jose\u0301 · rider-b" },
  ];
  const confirm = jest.fn();
  const show = entries => <CalendarImportPreview onConfirm={confirm} preview={{
    ...review({ ...lesson, status: "needs_choice" }), participant_options: participantOptions(entries, horses),
  }} />;
  const { rerender } = render(show(people));
  const label = "Rider for Morning lesson";
  const labels = optionsFor(label);
  expect(Object.keys(labels)).toHaveLength(people.length);
  expect(new Set(Object.values(labels).map(name => name.normalize("NFC"))).size).toBe(people.length);
  fireEvent.change(screen.getByLabelText(label), { target: { value: "rider-d" } });
  fireEvent.click(screen.getByRole("checkbox", { name: "Import Morning lesson" }));
  rerender(show([...people].reverse()));
  expect(optionsFor(label)).toEqual(labels);
  expect(screen.getByLabelText(label)).toHaveValue("rider-d");
  fireEvent.click(screen.getByRole("button", { name: "Confirm import" }));
  expect(confirm).toHaveBeenCalledWith([expect.objectContaining({ rider_id: "rider-d" })]);
});

test.each(["file", "link"])("%s preview shows and confirms participants outside the Lessons lists", async source => {
  const rosterRiders = [{ id: "roster-only-rider", full_name: "Roster-only rider" }];
  const rosterHorses = [{ id: "roster-only-horse", name: "Roster-only horse" }];
  const inferredRider = { id: "r_z_inferred", name: "Zoe North" };
  const inferredHorse = { id: "h_z_inferred", name: "Zinnia" };
  const ambiguousRiders = [{ id: "r_z_a", name: "Zoe West" }, { id: "r_z_b", name: "Zoe West" }];
  const ambiguousHorses = [{ id: "h_z_a", name: "Zephyr" }, { id: "h_z_b", name: "Zephyr" }];
  const inferred = { ...lesson, title: "Inferred lesson", status: "ready", rider_id: inferredRider.id,
    riders: [inferredRider], horses: [inferredHorse] };
  const ambiguous = { ...lesson, key: "ambiguous", title: "Ambiguous lesson", status: "needs_choice", rider_id: null,
    riders: ambiguousRiders, horses: ambiguousHorses };
  const data = { ...review(inferred, ambiguous), participant_options: {
    riders: [inferredRider, ...ambiguousRiders], horses: [inferredHorse, ...ambiguousHorses],
  } };
  const isLink = source === "link";
  const connection = { id: "connection", label: "Private calendar", can_use: true };
  const path = isLink ? `${connectionsPath}/${connection.id}` : "/calendar-import";
  api.get.mockImplementation(url => Promise.resolve({ data: {
    "/calendar-import/availability": { file_import: true, private_links: isLink, can_supply: true },
    [connectionsPath]: { can_supply: true, connections: [connection] },
  }[url] }));
  api.post.mockResolvedValueOnce({ data: isLink ? { ...data, receipt: "review-token" } : data })
    .mockResolvedValueOnce({ data: { results: [inferred, ambiguous].map(({ key }) => ({ key, status: "created" })) } });
  render(<CalendarImport scope={scope} user={{ id: "trainer" }} staff={[]} riders={rosterRiders} horses={rosterHorses} />);

  const ics = "BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n";
  if (isLink) {
    fireEvent.click(await screen.findByRole("button", { name: "Private link" }));
    fireEvent.click(await screen.findByRole("button", { name: "Preview", exact: true }));
  } else {
    fireEvent.change(await screen.findByLabelText("Calendar file (.ics)"), {
      target: { files: [new File([ics], "ordinary.ics", { type: "text/calendar" })] },
    });
    fireEvent.click(screen.getByRole("button", { name: "Preview file" }));
  }

  const inferredCheck = await screen.findByRole("checkbox", { name: "Import Inferred lesson" });
  await waitFor(() => expect(inferredCheck).toBeEnabled());
  fireEvent.click(inferredCheck);
  const inferredRiderPick = screen.getByLabelText("Rider for Inferred lesson");
  const inferredHorsePick = screen.getByLabelText("Lesson horse for Inferred lesson (optional)");
  expect(inferredRiderPick.selectedOptions[0]).toHaveTextContent("Zoe North");
  expect(inferredRiderPick).toHaveValue(inferredRider.id);
  expect(inferredHorsePick.selectedOptions[0]).toHaveTextContent("Zinnia");
  expect(inferredHorsePick).toHaveValue(inferredHorse.id);

  const riderLabel = "Rider for Ambiguous lesson";
  const horseLabel = "Lesson horse for Ambiguous lesson (optional)";
  expect(optionsFor(riderLabel)).toEqual({ r_z_inferred: "Zoe North", r_z_a: "Zoe West · r_z_a", r_z_b: "Zoe West · r_z_b" });
  expect(optionsFor(horseLabel)).toEqual({ h_z_inferred: "Zinnia", h_z_a: "Zephyr · h_z_a", h_z_b: "Zephyr · h_z_b" });
  fireEvent.change(screen.getByLabelText(riderLabel), { target: { value: "r_z_b" } });
  fireEvent.change(screen.getByLabelText(horseLabel), { target: { value: "h_z_b" } });
  fireEvent.click(screen.getByRole("checkbox", { name: "Import Ambiguous lesson" }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm import" }));
  await waitFor(() => expect(api.post).toHaveBeenLastCalledWith(`${path}/commit`, {
    ...(isLink ? { receipt: "review-token" } : { ics, trainer_user_id: "trainer" }),
    rows: [
      { key: inferred.key, rider_id: inferredRider.id, horse_id: inferredHorse.id,
        reviewed_match: { start: inferred.start, rider_id: inferredRider.id, horse_id: inferredHorse.id } },
      { key: ambiguous.key, rider_id: "r_z_b", horse_id: "h_z_b",
        reviewed_match: { start: ambiguous.start, rider_id: null, horse_id: null } },
    ],
  }, scope.requestConfig));
  expect(await screen.findByText("2 imported. 0 not imported.")).toBeInTheDocument();
});

test("a manager can choose either same-name trainer using the calendar options in both modes", async () => {
  const trainers = [
    { id: "at-home", full_name: "Robin Vale" }, { id: "visiting", full_name: "Robin Vale" },
    { id: "legacy-trainer", full_name: " \t " }, { id: "literal-name", full_name: "legacy-trainer" },
  ];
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
  expect(fileOptions["legacy-trainer"]).toContain("legacy-trainer");
  expect(new Set(Object.values(fileOptions).map(label => label.normalize("NFC"))).size).toBe(trainers.length);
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
