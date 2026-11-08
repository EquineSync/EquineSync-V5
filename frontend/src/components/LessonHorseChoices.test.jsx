import React from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import LessonHorseChoices from "./LessonHorseChoices";
import { api } from "../lib/api";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), put: jest.fn() }, activeBarn: { get: () => null } }));

const riders = [{ id: "r1", full_name: "Ada" }, { id: "r2", full_name: "Bea" }];
const horses = [{ id: "h1", name: "Apple" }, { id: "h2", name: "Berry" }, { id: "h3", name: "Clover" }];
const row = (over = {}) => ({ rider_id: "r1", label: "Select a lesson horse", enabled: false, horse_ids: [], horses: [], version: 0, ...over });
let rows;

function serve() {
  api.get.mockImplementation((url) => {
    const id = decodeURIComponent(url.split("/").pop());
    const answer = rows[id];
    if (answer instanceof Error || answer?.response) return Promise.reject(answer);
    return Promise.resolve({ data: answer || row({ rider_id: id }) });
  });
}

// Synchronous, so the first read can't settle before a test starts waiting for it (outside act).
function show(props = {}) {
  const user = userEvent.setup();
  render(<LessonHorseChoices riders={riders} horses={horses} {...props} />);
  return user;
}

const form = (name = "Ada") => screen.findByRole("form", { name: `Lesson horses for ${name}` });
const save = () => screen.getByRole("button", { name: "Save lesson horses" });
const optIn = (name = "Ada") => screen.getByRole("checkbox", { name: `Let ${name}'s family select a lesson horse` });

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "t1", barn_id: "barn-a", role: "trainer" };
  rows = {};
  serve();
});

test("the first rider's list loads, and Save waits for a change", async () => {
  rows.r1 = row({ enabled: true, horse_ids: ["h2"], horses: [{ id: "h2", name: "Berry" }], version: 3 });
  show();
  await form();
  expect(api.get).toHaveBeenCalledWith("/lesson-horse-choices/r1", expect.anything());
  expect(optIn()).toBeChecked();
  expect(screen.getByRole("checkbox", { name: "Berry" })).toBeChecked();
  expect(screen.getByRole("checkbox", { name: "Apple" })).not.toBeChecked();
  expect(save()).toBeDisabled();
});

test("opting a rider in sends the horses and the version read", async () => {
  rows.r1 = row({ version: 2 });
  const user = show();
  await form();
  await user.click(optIn());
  expect(save()).toBeDisabled();                                   // opted in with no horse: nothing for the family to pick
  expect(screen.getByText("Choose at least one horse, or turn this off.")).toBeInTheDocument();
  await user.click(screen.getByRole("checkbox", { name: "Clover" }));
  await user.click(screen.getByRole("checkbox", { name: "Apple" }));
  api.put.mockResolvedValue({ data: row({ enabled: true, horse_ids: ["h3", "h1"], horses: [{ id: "h3", name: "Clover" }, { id: "h1", name: "Apple" }], version: 3 }) });
  await user.click(save());
  expect(api.put).toHaveBeenCalledWith("/lesson-horse-choices/r1", { enabled: true, horse_ids: ["h3", "h1"], version: 2 }, expect.anything());
  expect(await screen.findByRole("status")).toHaveTextContent("Saved. Ada's family can select from 2 horses.");
  expect(save()).toBeDisabled();
});

test("turning it off keeps the list, and says the trainer assigns the horse", async () => {
  rows.r1 = row({ enabled: true, horse_ids: ["h1"], horses: [{ id: "h1", name: "Apple" }], version: 4 });
  const user = show();
  await form();
  await user.click(optIn());
  expect(screen.getByText(/While this is off the list is kept/)).toBeInTheDocument();
  api.put.mockResolvedValue({ data: row({ enabled: false, horse_ids: ["h1"], horses: [{ id: "h1", name: "Apple" }], version: 5 }) });
  await user.click(save());
  expect(api.put.mock.calls[0][1]).toEqual({ enabled: false, horse_ids: ["h1"], version: 4 });
  expect(await screen.findByRole("status")).toHaveTextContent("Saved. Ada's family can't select a horse, so you assign one.");
});

test("unticking and reticking the same horse is no change", async () => {
  rows.r1 = row({ enabled: true, horse_ids: ["h1", "h2"], horses: [{ id: "h1", name: "Apple" }, { id: "h2", name: "Berry" }], version: 1 });
  const user = show();
  await form();
  await user.click(screen.getByRole("checkbox", { name: "Apple" }));
  expect(save()).toBeEnabled();
  await user.click(screen.getByRole("checkbox", { name: "Apple" }));
  expect(save()).toBeDisabled();
});

test("a refusal shows the server's words and the list as it is now", async () => {
  rows.r1 = row({ version: 1 });
  const user = show();
  await form();
  await user.click(optIn());
  await user.click(screen.getByRole("checkbox", { name: "Apple" }));
  rows.r1 = row({ enabled: true, horse_ids: ["h2"], horses: [{ id: "h2", name: "Berry" }], version: 2 });
  api.put.mockRejectedValue({ response: { status: 409, data: { detail: { code: "version_changed", message: "This rider's lesson horses changed. Review them again." } } } });
  await user.click(save());
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("This rider's lesson horses changed. Review them again.");
  expect(alert).toHaveClass("text-equine-clay");
  await waitFor(() => expect(screen.getByRole("checkbox", { name: "Berry" })).toBeChecked());
  expect(screen.getByRole("checkbox", { name: "Apple" })).not.toBeChecked();
});

test("a lost reply that never landed keeps the edits, to save again with the same version", async () => {
  rows.r1 = row({ version: 1 });
  const user = show();
  await form();
  await user.click(optIn());
  await user.click(screen.getByRole("checkbox", { name: "Apple" }));
  api.put.mockRejectedValueOnce(new Error("Network Error"));
  await user.click(save());
  expect(await screen.findByRole("alert")).toHaveTextContent("We could not confirm that. Your changes are still here; save again.");
  expect(optIn()).toBeChecked();
  expect(screen.getByRole("checkbox", { name: "Apple" })).toBeChecked();
  api.put.mockResolvedValue({ data: row({ enabled: true, horse_ids: ["h1"], horses: [{ id: "h1", name: "Apple" }], version: 2 }) });
  await user.click(save());
  await waitFor(() => expect(api.put).toHaveBeenCalledTimes(2));
  expect(api.put.mock.calls[1][1]).toEqual(api.put.mock.calls[0][1]);
});

test("a lost reply whose read-back also fails keeps the edits and says so", async () => {
  rows.r1 = row({ version: 1 });
  const user = show();
  await form();
  await user.click(optIn());
  await user.click(screen.getByRole("checkbox", { name: "Apple" }));
  rows.r1 = new Error("Network Error");                            // the network is still down for the read-back
  api.put.mockRejectedValueOnce(new Error("Network Error"));
  await user.click(save());
  expect(await screen.findByRole("alert")).toHaveTextContent("We could not confirm that, or read the list back. Your changes are still here; save again.");
  expect(optIn()).toBeChecked();
  expect(screen.getByRole("checkbox", { name: "Apple" })).toBeChecked();
  expect(save()).toBeEnabled();
  rows.r1 = row({ version: 1 });
  api.put.mockResolvedValue({ data: row({ enabled: true, horse_ids: ["h1"], horses: [{ id: "h1", name: "Apple" }], version: 2 }) });
  await user.click(save());
  await waitFor(() => expect(api.put).toHaveBeenCalledTimes(2));
  expect(api.put.mock.calls[1][1]).toEqual(api.put.mock.calls[0][1]);   // the same version: a save that landed would be refused
});

test("a lost reply that did land is reported as saved", async () => {
  rows.r1 = row({ version: 1 });
  const user = show();
  await form();
  await user.click(optIn());
  await user.click(screen.getByRole("checkbox", { name: "Berry" }));
  rows.r1 = row({ enabled: true, horse_ids: ["h2"], horses: [{ id: "h2", name: "Berry" }], version: 2 });
  api.put.mockRejectedValueOnce({ response: { status: 502 } });
  await user.click(save());
  expect(await screen.findByRole("status")).toHaveTextContent("Saved. Ada's family can select from 1 horse.");
  expect(save()).toBeDisabled();
});

test("a lost reply after another change shows that change, and never saves over it", async () => {
  rows.r1 = row({ version: 1 });
  const user = show();
  await form();
  await user.click(optIn());
  await user.click(screen.getByRole("checkbox", { name: "Apple" }));
  rows.r1 = row({ enabled: true, horse_ids: ["h3"], horses: [{ id: "h3", name: "Clover" }], version: 2 });
  api.put.mockRejectedValueOnce(new Error("Network Error"));
  await user.click(save());
  expect(await screen.findByRole("alert")).toHaveTextContent("This rider's lesson horses changed. Review them again.");
  expect(screen.getByRole("checkbox", { name: "Clover" })).toBeChecked();
  expect(screen.getByRole("checkbox", { name: "Apple" })).not.toBeChecked();
  expect(save()).toBeDisabled();
});

test("choosing another rider loads their list, and the form waits while saving", async () => {
  rows.r2 = row({ rider_id: "r2", enabled: true, horse_ids: ["h3"], horses: [{ id: "h3", name: "Clover" }], version: 7 });
  const user = show();
  await form();
  await user.selectOptions(screen.getByRole("combobox", { name: "Rider" }), "r2");
  await form("Bea");
  expect(api.get).toHaveBeenLastCalledWith("/lesson-horse-choices/r2", expect.anything());
  expect(screen.getByRole("checkbox", { name: "Clover" })).toBeChecked();
  let answer;
  api.put.mockImplementation(() => new Promise((resolve) => { answer = resolve; }));
  await user.click(screen.getByRole("checkbox", { name: "Apple" }));
  await user.click(save());
  expect(screen.getByRole("combobox", { name: "Rider" })).toBeDisabled();
  expect(screen.getByRole("checkbox", { name: "Clover" })).toBeDisabled();
  expect(api.put.mock.calls[0][0]).toBe("/lesson-horse-choices/r2");
  expect(api.put.mock.calls[0][1].version).toBe(7);
  answer({ data: row({ rider_id: "r2", enabled: true, horse_ids: ["h3", "h1"], horses: [], version: 8 }) });
  expect(await screen.findByRole("status")).toHaveTextContent("Saved. Bea's family can select from 2 horses.");
});

test("a slow read for an earlier rider never fills the form for the one chosen since", async () => {
  let late;
  api.get.mockImplementation((url) => (url.endsWith("/r1")
    ? new Promise((resolve) => { late = resolve; })
    : Promise.resolve({ data: row({ rider_id: "r2", enabled: true, horse_ids: ["h3"], horses: [{ id: "h3", name: "Clover" }], version: 7 }) })));
  const user = show();
  await screen.findByText("Loading lesson horses…");
  await user.selectOptions(screen.getByRole("combobox", { name: "Rider" }), "r2");
  await form("Bea");
  await act(async () => {
    late({ data: row({ rider_id: "r1", enabled: true, horse_ids: ["h1"], horses: [{ id: "h1", name: "Apple" }], version: 2 }) });
  });
  expect(screen.getByRole("form", { name: "Lesson horses for Bea" })).toBeInTheDocument();
  expect(screen.getByRole("checkbox", { name: "Clover" })).toBeChecked();
  expect(screen.getByRole("checkbox", { name: "Apple" })).not.toBeChecked();
});

test("an approved horse the trainer's horse list lacks is still shown and can be removed", async () => {
  rows.r1 = row({ enabled: true, horse_ids: ["h9"], horses: [{ id: "h9", name: "Dusty" }], version: 1 });
  const user = show();
  await form();
  expect(screen.getByRole("checkbox", { name: "Dusty" })).toBeChecked();
  await user.click(screen.getByRole("checkbox", { name: "Dusty" }));
  await user.click(screen.getByRole("checkbox", { name: "Apple" }));
  api.put.mockResolvedValue({ data: row({ enabled: true, horse_ids: ["h1"], horses: [{ id: "h1", name: "Apple" }], version: 2 }) });
  await user.click(save());
  expect(api.put.mock.calls[0][1].horse_ids).toEqual(["h1"]);
});

test.each([
  ["lessons or the option off", { response: { status: 404, data: { detail: "Not found" } } }],
  ["not a trainer", { response: { status: 403, data: { detail: "A rider's lesson horses are chosen by their trainer." } } }],
])("the section hides when %s", async (_case, answer) => {
  rows.r1 = answer;
  show();
  await waitFor(() => expect(screen.queryByTestId("lesson-horse-choices")).not.toBeInTheDocument());
});

test("a rider no longer current says so, and another rider still loads", async () => {
  rows.r1 = { response: { status: 404, data: { detail: "Rider not found" } } };
  const user = show();
  expect(await screen.findByText("This rider is no longer current, so they have no lesson horses.")).toBeInTheDocument();
  await user.selectOptions(screen.getByRole("combobox", { name: "Rider" }), "r2");
  await form("Bea");
});

test("a list that cannot be loaded says so and can be retried", async () => {
  rows.r1 = new Error("Network Error");
  const user = show();
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("could not be loaded");
  rows.r1 = row({ version: 1 });
  await user.click(within(alert).getByRole("button", { name: "Try again" }));
  await form();
});

test("with no riders there is nothing to show and nothing is read", async () => {
  show({ riders: [] });
  expect(screen.queryByTestId("lesson-horse-choices")).not.toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalled();
});

test("riders that arrive after the first render load the first one", async () => {
  const { rerender } = render(<LessonHorseChoices riders={[]} horses={horses} />);
  rerender(<LessonHorseChoices riders={riders} horses={horses} />);
  await form();
  expect(api.get).toHaveBeenCalledWith("/lesson-horse-choices/r1", expect.anything());
});

test("the section uses only defined colour tokens, and none the colour rule bans", () => {
  const fs = jest.requireActual("fs");
  const path = jest.requireActual("path");
  const defined = new Set(Object.keys(jest.requireActual("../../tailwind.config.js").theme.extend.colors.equine));
  const source = fs.readFileSync(path.join(__dirname, "LessonHorseChoices.jsx"), "utf8");
  const used = [...source.matchAll(/[a-z]+-equine-([A-Za-z0-9]+)/g)].map((match) => match[1]);
  expect(used.length).toBeGreaterThan(0);
  expect(used.filter((token) => !defined.has(token))).toEqual([]);
  expect(source).not.toMatch(/text-equine-(platinum|inkSoft|amber|graphite)/);
});
