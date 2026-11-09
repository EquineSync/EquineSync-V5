import React from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import LessonRequestsPanel from "./LessonRequestsPanel";
import { api } from "../lib/api";

// FF-15-R004 slice 2: the family's "Select a lesson horse", read by the opening (never by the trainer's id).
let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null } }));

const riders = [{ id: "r1", name: "Ada" }, { id: "r2", name: "Bea" }];
const open = { opening_id: "o1", date: "2026-11-10", start_time: "2026-11-10T10:00:00-07:00", duration_min: 45, trainer_name: "Tess", standing_for_rider_id: null, for_rider_ids: ["r1"] };
const both = { ...open, opening_id: "o2", for_rider_ids: ["r1", "r2"] };
const APPLE = { id: "h1", name: "Apple" };
const BERRY = { id: "h2", name: "Berry" };
let times, requests, choices;

function serve() {
  api.get.mockImplementation((url, config) => {
    if (url.includes("find-a-time")) return Promise.resolve({ data: { times } });
    if (url.includes("horse-choices")) {
      const answer = choices[`${config.params.opening_id}:${config.params.rider_id}`];
      if (answer instanceof Error || answer?.response) return Promise.reject(answer);
      return Promise.resolve({ data: answer || { enabled: false, horses: [] } });
    }
    return Promise.resolve({ data: { requests, note: "A request is not a booking." } });
  });
}

async function openPanel() {
  const user = userEvent.setup();
  render(<LessonRequestsPanel riders={riders} />);
  await user.click(screen.getByRole("button", { name: "Find a lesson time" }));
  await screen.findByText("Your requests");
  return user;
}

const selector = () => screen.queryByRole("combobox", { name: /Select a lesson horse/ });
const askAda = () => screen.getByRole("button", { name: "Ask for this time for Ada" });

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "u1", barn_id: "barn-a", role: "parent" };
  times = [open]; requests = []; choices = { "o1:r1": { enabled: true, horses: [APPLE, BERRY] } };
  serve();
});

test("the horses are read by the opening and rider, never by the trainer's id", async () => {
  await openPanel();
  await screen.findByRole("combobox", { name: /Select a lesson horse/ });
  const reads = api.get.mock.calls.filter(([url]) => url === "/my-lessons/horse-choices");
  expect(reads.map(([, config]) => config.params)).toEqual([{ opening_id: "o1", rider_id: "r1" }]);
  expect(reads[0][1].timeout).toBe(10000);                        // a read that hangs ends, so the times can show
});

test("the trainer chooses unless the family picks, and a pick is sent with the request", async () => {
  const user = await openPanel();
  const select = await screen.findByRole("combobox", { name: /Select a lesson horse/ });
  expect(select).toHaveValue("");
  expect(within(select).getAllByRole("option").map((option) => option.textContent)).toEqual(["Let the trainer choose", "Apple", "Berry"]);
  expect(screen.getByText(/confirms the horse when they confirm the lesson, and may choose another/)).toBeInTheDocument();
  api.post.mockResolvedValue({ data: {} });
  await user.click(askAda());
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1]).not.toHaveProperty("horse_id");
  await screen.findByText(/isn't booked until they confirm/);
  await user.selectOptions(screen.getByRole("combobox", { name: /Select a lesson horse/ }), "h2");
  await user.click(askAda());
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1]).toEqual(expect.objectContaining({ opening_id: "o1", rider_id: "r1", horse_id: "h2" }));
});

test.each([
  ["the option is off", { enabled: false, horses: [] }],
  ["the reply says off, whatever it lists", { enabled: false, horses: [APPLE] }],
  ["the list is empty", { enabled: true, horses: [] }],
  ["the switch is off (404)", { response: { status: 404, data: { detail: "Not found" } } }],
  ["a minor's own login (403)", { response: { status: 403, data: { detail: "No" } } }],
])("with nothing to choose (%s) there is no selector and no horse is sent", async (_case, answer) => {
  choices = { "o1:r1": answer };
  const user = await openPanel();
  await waitFor(() => expect(api.get.mock.calls.some(([url]) => url === "/my-lessons/horse-choices")).toBe(true));
  expect(selector()).not.toBeInTheDocument();
  expect(screen.queryByText(/couldn't be loaded/)).not.toBeInTheDocument();
  api.post.mockResolvedValue({ data: {} });
  await user.click(askAda());
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1]).not.toHaveProperty("horse_id");
});

test.each([["no reply", new Error("Network Error")], ["a server error", { response: { status: 503 } }]])(
  "a read that fails (%s) says the trainer will choose, and the times still show", async (_case, answer) => {
    choices = { "o1:r1": answer };
    await openPanel();
    expect(await screen.findByText("Lesson horses couldn't be loaded, so the trainer will choose one.")).toBeInTheDocument();
    expect(selector()).not.toBeInTheDocument();
    expect(askAda()).toBeEnabled();
  });

test("after a lost reply the horse is held, and the retry sends the same id and horse", async () => {
  const user = await openPanel();
  await user.selectOptions(await screen.findByRole("combobox", { name: /Select a lesson horse/ }), "h1");
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  await user.click(askAda());
  expect(await screen.findByRole("alert")).toHaveTextContent("it will not be sent twice");
  const select = screen.getByRole("combobox", { name: /Select a lesson horse/ });
  expect(select).toBeDisabled();
  expect(select).toHaveValue("h1");
  api.post.mockResolvedValue({ data: {} });
  await user.click(askAda());
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  const [first, second] = api.post.mock.calls.map(([, body]) => body);
  expect(second).toEqual(first);
  expect(second.horse_id).toBe("h1");
});

test("the retry keeps its horse even when a reload drops it from the list", async () => {
  const user = await openPanel();
  await user.selectOptions(await screen.findByRole("combobox", { name: /Select a lesson horse/ }), "h2");
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  await user.click(askAda());
  await screen.findByRole("alert");
  choices = { "o1:r1": { enabled: true, horses: [APPLE] } };       // Berry left the list meanwhile
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "horse_not_approved", message: "That horse is not one of this rider's lesson horses with this trainer." } } } });
  await user.click(askAda());
  expect(await screen.findByRole("alert")).toHaveTextContent("not one of this rider's lesson horses");
  expect(api.post.mock.calls[1][1]).toEqual(api.post.mock.calls[0][1]);   // the same body, so the server could replay it
  // The refusal ended the attempt and reloaded: the pick is gone, so the trainer chooses, and the next ask is new.
  await waitFor(() => expect(screen.getByRole("combobox", { name: /Select a lesson horse/ })).toHaveValue(""));
  expect(screen.getByRole("combobox", { name: /Select a lesson horse/ })).toBeEnabled();
  api.post.mockResolvedValue({ data: {} });
  await user.click(askAda());
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
  expect(api.post.mock.calls[2][1]).not.toHaveProperty("horse_id");
  expect(api.post.mock.calls[2][1].request_id).not.toBe(api.post.mock.calls[0][1].request_id);
});

test("a held horse that left the list on reopening still shows, and the retry sends it", async () => {
  const user = await openPanel();
  await user.selectOptions(await screen.findByRole("combobox", { name: /Select a lesson horse/ }), "h2");
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  await user.click(askAda());
  await screen.findByRole("alert");
  await user.click(screen.getByRole("button", { name: "Find a lesson time" }));   // close
  choices = { "o1:r1": { enabled: true, horses: [APPLE] } };       // Berry left the list meanwhile
  await user.click(screen.getByRole("button", { name: "Find a lesson time" }));   // reopen: a fresh read
  await screen.findByText("Your requests");
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === "/my-lessons/horse-choices")).toHaveLength(2));
  const select = await screen.findByRole("combobox", { name: /Select a lesson horse/ });
  expect(select).toBeDisabled();
  expect(select).toHaveValue("h2");
  expect(within(select).getByRole("option", { name: "Berry" })).toBeInTheDocument();
  api.post.mockResolvedValue({ data: {} });
  await user.click(askAda());
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1]).toEqual(api.post.mock.calls[0][1]);
  expect(api.post.mock.calls[1][1].horse_id).toBe("h2");
});

test("a pick that had left the list when asked is not shown as held, and the retry sends no horse", async () => {
  choices = { "o1:r1": { enabled: true, horses: [APPLE, BERRY] } };
  const user = await openPanel();
  await user.selectOptions(await screen.findByRole("combobox", { name: /Select a lesson horse/ }), "h1");
  choices = { "o1:r1": { enabled: true, horses: [BERRY] } };         // Apple leaves the list
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "time_taken", message: "That time is no longer open." } } } });
  await user.click(askAda());                                        // refused for another reason: the pick is kept
  await screen.findByText("That time is no longer open.");
  await waitFor(() => expect(within(screen.getByRole("combobox", { name: /Select a lesson horse/ })).queryByRole("option", { name: "Apple" })).not.toBeInTheDocument());
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  await user.click(askAda());                                        // Apple is off the list: this attempt holds no horse
  await screen.findByText(/it will not be sent twice/);
  expect(api.post.mock.calls[1][1]).not.toHaveProperty("horse_id");
  await user.click(screen.getByRole("button", { name: "Find a lesson time" }));
  choices = { "o1:r1": { enabled: true, horses: [APPLE, BERRY] } };  // the trainer puts Apple back
  await user.click(screen.getByRole("button", { name: "Find a lesson time" }));
  await screen.findByText("Your requests");
  const select = await screen.findByRole("combobox", { name: /Select a lesson horse/ });
  expect(select).toBeDisabled();
  expect(select).toHaveValue("");                                    // what the retry sends: no horse
  api.post.mockResolvedValue({ data: {} });
  await user.click(askAda());
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
  expect(api.post.mock.calls[2][1]).toEqual(api.post.mock.calls[1][1]);
});

test("a held choice of no horse stays none when a list appears", async () => {
  choices = {};
  const user = await openPanel();
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  await user.click(askAda());
  await screen.findByRole("alert");
  await user.click(screen.getByRole("button", { name: "Find a lesson time" }));
  choices = { "o1:r1": { enabled: true, horses: [APPLE] } };
  await user.click(screen.getByRole("button", { name: "Find a lesson time" }));
  const select = await screen.findByRole("combobox", { name: /Select a lesson horse/ });
  expect(select).toBeDisabled();
  expect(select).toHaveValue("");
  api.post.mockResolvedValue({ data: {} });
  await user.click(askAda());
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1]).toEqual(api.post.mock.calls[0][1]);
  expect(api.post.mock.calls[1][1]).not.toHaveProperty("horse_id");
});

test("with two riders the selector follows the rider being asked for", async () => {
  times = [both];
  choices = { "o2:r1": { enabled: true, horses: [APPLE] } };
  const user = await openPanel();
  await screen.findByRole("combobox", { name: /Select a lesson horse/ });
  await user.selectOptions(screen.getByRole("combobox", { name: "Rider" }), "r2");
  expect(selector()).not.toBeInTheDocument();                     // Bea has no list with this trainer
  api.post.mockResolvedValue({ data: {} });
  await user.click(screen.getByRole("button", { name: "Ask for this time" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1]).toEqual(expect.objectContaining({ rider_id: "r2" }));
  expect(api.post.mock.calls[0][1]).not.toHaveProperty("horse_id");
});

test("a pick for one rider is not sent for another", async () => {
  times = [both];
  choices = { "o2:r1": { enabled: true, horses: [APPLE] }, "o2:r2": { enabled: true, horses: [APPLE, BERRY] } };
  const user = await openPanel();
  await user.selectOptions(await screen.findByRole("combobox", { name: /Select a lesson horse/ }), "h1");
  await user.selectOptions(screen.getByRole("combobox", { name: "Rider" }), "r2");
  expect(screen.getByRole("combobox", { name: /Select a lesson horse/ })).toHaveValue("");
  api.post.mockResolvedValue({ data: {} });
  await user.click(screen.getByRole("button", { name: "Ask for this time" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1]).not.toHaveProperty("horse_id");
});

test("a request names the horse the family asked for", async () => {
  requests = [{ id: "q1", version: 1, status: "pending", rider_id: "r1", start_time: open.start_time, trainer_name: "Tess", horse_id: "h2", horse_name: "Berry" }];
  await openPanel();
  expect(screen.getByText("Horse asked for: Berry")).toBeInTheDocument();   // true for whoever reads it, not only who asked
});

test("a held horse is not called the trainer's choice when the reopened read fails", async () => {
  const user = await openPanel();
  await user.selectOptions(await screen.findByRole("combobox", { name: /Select a lesson horse/ }), "h2");
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  await user.click(askAda());
  await screen.findByRole("alert");
  await user.click(screen.getByRole("button", { name: "Find a lesson time" }));
  choices = { "o1:r1": new Error("Network Error") };
  await user.click(screen.getByRole("button", { name: "Find a lesson time" }));
  await screen.findByText("Your requests");
  expect(screen.getByRole("combobox", { name: /Select a lesson horse/ })).toHaveValue("h2");
  expect(screen.queryByText(/so the trainer will choose one/)).not.toBeInTheDocument();
});

test("the times wait for their horses, so no selector shows an earlier list", async () => {
  const user = await openPanel();
  await screen.findByRole("combobox", { name: /Select a lesson horse/ });
  await user.click(screen.getByRole("button", { name: "Find a lesson time" }));
  let answer;
  choices = { "o1:r1": { enabled: true, horses: [APPLE] } };
  const served = api.get.getMockImplementation();
  api.get.mockImplementation((url, config) => (url.includes("horse-choices")
    ? new Promise((resolve) => { answer = () => resolve({ data: choices["o1:r1"] }); }) : served(url, config)));
  await user.click(screen.getByRole("button", { name: "Find a lesson time" }));
  await waitFor(() => expect(answer).toBeDefined());
  expect(screen.getByText("Loading lesson times…")).toBeInTheDocument();
  expect(selector()).not.toBeInTheDocument();
  await act(async () => { answer(); });
  const select = await screen.findByRole("combobox", { name: /Select a lesson horse/ });
  expect(within(select).getAllByRole("option").map((option) => option.textContent)).toEqual(["Let the trainer choose", "Apple"]);
});

test("a pick is cleared once its request is sent, so asking again starts with the trainer's choice", async () => {
  const user = await openPanel();
  await user.selectOptions(await screen.findByRole("combobox", { name: /Select a lesson horse/ }), "h2");
  api.post.mockResolvedValue({ data: {} });
  const waiting = { id: "q1", version: 1, status: "pending", rider_id: "r1", opening_id: "o1", date: open.date, start_time: open.start_time, trainer_name: "Tess", horse_id: "h2", horse_name: "Berry" };
  requests = [waiting];
  await user.click(askAda());
  await screen.findByText("You've asked for this time.");
  requests = [];
  await user.click(screen.getByRole("button", { name: "Withdraw request" }));
  await screen.findByText("Request withdrawn.");
  expect(await screen.findByRole("combobox", { name: /Select a lesson horse/ })).toHaveValue("");
});

test("with the option switched off one read is made, not one per time and rider", async () => {
  times = [open, both];
  choices = { "o1:r1": { response: { status: 404, data: { detail: "Not found" } } } };
  await openPanel();
  expect(api.get.mock.calls.filter(([url]) => url === "/my-lessons/horse-choices")).toHaveLength(1);
  expect(selector()).not.toBeInTheDocument();
});

test("an opening the rider can't ask about doesn't stop the other reads", async () => {
  times = [open, both];
  choices = { "o1:r1": { response: { status: 404, data: { detail: "Opening not found" } } }, "o2:r1": { enabled: true, horses: [APPLE] } };
  await openPanel();
  expect(api.get.mock.calls.filter(([url]) => url === "/my-lessons/horse-choices").map(([, config]) => config.params))
    .toEqual([{ opening_id: "o1", rider_id: "r1" }, { opening_id: "o2", rider_id: "r1" }, { opening_id: "o2", rider_id: "r2" }]);
  expect(screen.getAllByRole("combobox", { name: /Select a lesson horse/ })).toHaveLength(1);
});

test("a standing time reads no horses", async () => {
  times = [{ ...open, opening_id: "o3", standing_for_rider_id: "r1" }];
  await openPanel();
  expect(api.get.mock.calls.some(([url]) => url === "/my-lessons/horse-choices")).toBe(false);
});

test("the panel uses only defined colour tokens, and none the colour rule bans", () => {
  const fs = jest.requireActual("fs");
  const path = jest.requireActual("path");
  const defined = new Set(Object.keys(jest.requireActual("../../tailwind.config.js").theme.extend.colors.equine));
  const source = fs.readFileSync(path.join(__dirname, "LessonRequestsPanel.jsx"), "utf8");
  const used = [...source.matchAll(/[a-z]+-equine-([A-Za-z0-9]+)/g)].map((match) => match[1]);
  expect(used.length).toBeGreaterThan(0);
  expect(used.filter((token) => !defined.has(token))).toEqual([]);
  expect(source).not.toMatch(/text-equine-(platinum|inkSoft|amber|graphite)/);
});
