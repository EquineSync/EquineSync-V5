// FF-01-R006 (R006-1c-2), the lead (24 Nov 2026): "A 401 means the same thing on every screen: clear what was shown and
// say "Sign in again to see this." A 403 or 404 and a plain failure stay exactly as each screen has them today."
// Health Overview has five reads behind one catch: the upcoming visits (GET /tasks, twice), the vet records, the farrier
// history, the injuries, and the horse names the rows are labelled with. A 403 and no response are in
// Health.loadStates.test.jsx ("a refusal is said in neutral words: no connection hint, no reason, nothing to try
// again", "a failed read says so and never reads as nothing on file", "horse names that could not be loaded are said,
// not hidden").
import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import Health from "./Health";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
jest.mock("../lib/ownerNeeded", () => ({ withMergedHorses: () => ({}) }));

// path prefix -> answer; anything else answers an empty list
const serve = (routes) => api.get.mockImplementation((path) => {
  const hit = Object.keys(routes).find((prefix) => path.startsWith(prefix));
  return hit ? routes[hit](path) : Promise.resolve({ data: path.startsWith("/tasks") ? { items: [] } : [] });
});
const mount = async () => { await act(async () => { render(<Health />); }); };
const status = (code) => () => Promise.reject({ response: { status: code, data: { detail: "said by the server" } } });
// A request held open until the test ends it.
const held = () => {
  const request = {};
  request.promise = new Promise((resolve, reject) => { request.answer = resolve; request.fail = reject; });
  return request;
};
const reads = (prefix) => api.get.mock.calls.filter(([path]) => path.startsWith(prefix)).length;
const tryAgainIn = async (testid) => {
  await act(async () => { fireEvent.click(within(screen.getByTestId(testid)).getByRole("button", { name: "Try again" })); });
};

// One row for each read. The visits are asked for twice (vet, then farrier): only the vet answer has one.
const answers = {
  "/tasks": (path) => Promise.resolve({ data: { items: path.includes("category=vet")
    ? [{ id: "t1", title: "Spring shots", category: "vet", status: "scheduled", scheduled_at: "2026-12-01T15:00:00Z", linked_horse_ids: [] }] : [] } }),
  "/vet-records": () => Promise.resolve({ data: [{ id: "v1", horse_id: "h1", title: "Coggins", date: "2026-11-01" }] }),
  "/farrier-history": () => Promise.resolve({ data: [{ id: "f1", horse_id: "h1", farrier_name: "Sam Smith", date: "2026-11-01" }] }),
  "/injuries": () => Promise.resolve({ data: [{ id: "i1", horse_id: "h1", title: "Heel cut", status: "active" }] }),
  "/horses": () => Promise.resolve({ data: [{ id: "h1", name: "Comet" }] }),
};
// The four sections: where each reads, the name its lines carry, what it shows when answered, and its empty line.
const SECTIONS = [
  { name: "upcoming visits", path: "/tasks", what: "visits", shown: () => screen.queryByTestId("upcoming-t1"), empty: /No vet or farrier visits scheduled/ },
  { name: "vet records", path: "/vet-records", what: "vet-records", shown: () => screen.queryByText(/Coggins/), empty: "No vet records yet." },
  { name: "farrier visits", path: "/farrier-history", what: "farrier-visits", shown: () => screen.queryByText(/Sam Smith/), empty: /Farrier visits will appear here/ },
  { name: "injuries", path: "/injuries", what: "injuries", shown: () => screen.queryByText(/Heel cut/), empty: "No active injuries." },
];
const signedOutLines = () => document.querySelectorAll("[data-testid$='-read-signed-out']");

describe.each(SECTIONS)("$name", (section) => {
  test("a 401 clears the rows it showed and says to sign in again; a later Try again never shows them while it reads", async () => {
    // The horse names fail plainly throughout, so there is always a Try again that reads everything again.
    const second = held();
    const third = held();
    let phase = 1;
    serve({ ...answers, "/horses": status(500),
      [section.path]: (path) => (phase === 1 ? answers[section.path](path) : phase === 2 ? second.promise : third.promise) });
    await mount();
    expect(section.shown()).toBeInTheDocument();
    phase = 2;
    await tryAgainIn("health-failed-horses");
    // Just before the 401: this read is out again, and what it showed last time is still on the page.
    expect(section.shown()).toBeInTheDocument();
    expect(screen.queryByTestId(`health-${section.what}-read-signed-out`)).toBeNull();
    const asked = reads(section.path);

    await act(async () => { second.fail({ response: { status: 401, data: { detail: "Not authenticated" } } }); });

    expect(screen.getByTestId(`health-${section.what}-read-signed-out`)).toHaveTextContent(/^Sign in again to see this\.$/);
    expect(section.shown()).toBeNull();
    expect(screen.queryByTestId(`health-failed-${section.what}`)).toBeNull();
    expect(screen.queryByTestId(`health-refused-${section.what}`)).toBeNull();
    expect(screen.queryByText(section.empty)).toBeNull();
    expect(screen.queryByText("Not authenticated")).toBeNull();
    // Each section says its own: the other three still show what they read, and only this one says to sign in.
    for (const other of SECTIONS.filter((each) => each !== section)) expect(other.shown()).toBeInTheDocument();
    expect(signedOutLines()).toHaveLength(1);
    // No further read is started.
    expect(reads(section.path)).toBe(asked);

    // The rows were cleared, not hidden: when everything is read again, this section says it is loading.
    phase = 3;
    await tryAgainIn("health-failed-horses");
    expect(section.shown()).toBeNull();
    expect(screen.queryByTestId(`health-${section.what}-read-signed-out`)).toBeNull();
    expect(screen.getAllByRole("status").some((el) => el.textContent === "Loading…")).toBe(true);
  });
});

test("a 401 on the upcoming visits read clears its count too: the pill is not drawn, never 'Not loaded'", async () => {
  const second = held();
  let phase = 1;
  serve({ ...answers, "/horses": status(500), "/tasks": (path) => (phase === 1 ? answers["/tasks"](path) : second.promise) });
  await mount();
  const card = screen.getByTestId("upcoming-visits-card");
  phase = 2;
  await tryAgainIn("health-failed-horses");
  // Just before the 401: the count from the last answer is still in the pill.
  expect(card.querySelector("[data-tone]")).toHaveTextContent("1 scheduled");

  await act(async () => { second.fail({ response: { status: 401 } }); });

  expect(screen.getByTestId("health-visits-read-signed-out")).toBeInTheDocument();
  expect(card.querySelector("[data-tone]")).toBeNull();
  expect(card).not.toHaveTextContent("1 scheduled");
  expect(card).not.toHaveTextContent("Not loaded");
  expect(card).not.toHaveTextContent("Not available");
  expect(within(card).getByRole("heading", { name: "Upcoming visits" })).toBeInTheDocument();
});

test("a 401 on the horse names read clears the names and says to sign in again where its failure line shows", async () => {
  // The injuries fail plainly, so there is a Try again that reads everything again.
  const second = held();
  let phase = 1;
  serve({ ...answers, "/injuries": status(500), "/horses": () => (phase === 1 ? answers["/horses"]() : second.promise) });
  await mount();
  expect(screen.getByText(/Comet — Coggins/)).toBeInTheDocument();
  phase = 2;
  await tryAgainIn("health-failed-injuries");
  // Just before the 401: the names from the last answer are still on the rows.
  expect(screen.getByText(/Comet — Coggins/)).toBeInTheDocument();
  expect(screen.getByText(/Comet · Sam Smith/)).toBeInTheDocument();
  expect(screen.queryByTestId("health-horses-read-signed-out")).toBeNull();
  const asked = reads("/horses");

  await act(async () => { second.fail({ response: { status: 401 } }); });

  expect(screen.getByTestId("health-horses-read-signed-out")).toHaveTextContent(/^Sign in again to see this\.$/);
  expect(screen.queryByTestId("health-failed-horses")).toBeNull();
  expect(screen.queryByTestId("health-refused-horses")).toBeNull();
  expect(screen.queryByText(/Horse names could not be loaded/)).toBeNull();
  // The names this read gave are gone; the records, read by their own reads, stay and say "Horse".
  expect(screen.queryByText(/Comet/)).toBeNull();
  expect(screen.getByText(/Horse — Coggins/)).toBeInTheDocument();
  expect(screen.getByText(/Horse · Sam Smith/)).toBeInTheDocument();
  expect(signedOutLines()).toHaveLength(1);
  expect(reads("/horses")).toBe(asked);
});

// The lead (27 Nov 2026): "When the visits read's sign-in line is shown, the horse-names read does not say it again in
// the same card. Keep the two reads' states separate underneath; only the drawing changes."
test("when the visits read and the horse names read both answer 401, the Upcoming visits card says to sign in again once, for the visits", async () => {
  // The injuries fail plainly, so there is a Try again that reads everything again.
  const visits = held();
  const names = held();
  const namesAgain = held();
  let phase = 1;
  serve({ ...answers, "/injuries": status(500), "/tasks": (path) => (phase === 2 ? visits.promise : answers["/tasks"](path)),
    "/horses": () => (phase === 1 ? answers["/horses"]() : phase === 2 ? names.promise : namesAgain.promise) });
  await mount();
  const card = screen.getByTestId("upcoming-visits-card");
  const linesInCard = () => [...card.querySelectorAll("[data-testid$='-read-signed-out']")].map((line) => line.dataset.testid);
  phase = 2;
  await tryAgainIn("health-failed-injuries");
  // Just before the 401s: the visit and the names from the last answers are still shown, and the card says no line.
  expect(screen.getByTestId("upcoming-t1")).toBeInTheDocument();
  expect(screen.getByText(/Comet — Coggins/)).toBeInTheDocument();
  expect(linesInCard()).toEqual([]);

  await act(async () => { names.fail({ response: { status: 401 } }); });
  // Only the horse names read is signed out: its own line shows.
  expect(linesInCard()).toEqual(["health-horses-read-signed-out"]);

  await act(async () => { visits.fail({ response: { status: 401 } }); });
  // Both are signed out: the card says it once, and it is the visits read's line.
  expect(linesInCard()).toEqual(["health-visits-read-signed-out"]);
  expect(screen.queryByTestId("health-horses-read-signed-out")).toBeNull();
  // Each read still cleared what it had shown: the visit and its count, and the names on the other cards' rows.
  expect(screen.queryByTestId("upcoming-t1")).toBeNull();
  expect(card.querySelector("[data-tone]")).toBeNull();
  expect(screen.queryByText(/Comet/)).toBeNull();
  expect(screen.getByText(/Horse — Coggins/)).toBeInTheDocument();

  // The two states are still their own: when the visits answer again and the names are still signed out, the names'
  // line is drawn again.
  phase = 3;
  await tryAgainIn("health-failed-injuries");
  await act(async () => { namesAgain.fail({ response: { status: 401 } }); });
  expect(screen.getByTestId("upcoming-t1")).toBeInTheDocument();
  expect(linesInCard()).toEqual(["health-horses-read-signed-out"]);
});

test("a first load where every read answers 401 says to sign in again once in each card, with nothing to try again and no pill", async () => {
  const first = held();
  serve({ "/tasks": () => first.promise, "/vet-records": () => first.promise, "/farrier-history": () => first.promise,
    "/injuries": () => first.promise, "/horses": () => first.promise });
  await mount();
  expect(screen.getAllByRole("status").filter((el) => el.textContent === "Loading…")).toHaveLength(4);

  await act(async () => { first.fail({ response: { status: 401 } }); });

  for (const what of ["visits", "vet-records", "farrier-visits", "injuries"]) {
    expect(screen.getByTestId(`health-${what}-read-signed-out`)).toHaveTextContent(/^Sign in again to see this\.$/);
  }
  // One line in each of the four cards: the horse names read does not say it again beside the visits read's line.
  expect(screen.queryByTestId("health-horses-read-signed-out")).toBeNull();
  expect(signedOutLines()).toHaveLength(4);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  expect(screen.queryByText(/could not be loaded/)).toBeNull();
  expect(screen.queryByText("Not loaded")).toBeNull();
  expect(screen.getByTestId("upcoming-visits-card").querySelector("[data-tone]")).toBeNull();
  expect(screen.queryByText("No vet records yet.")).toBeNull();
  expect(screen.queryByText("No active injuries.")).toBeNull();
});

// Unchanged.
test("a 404 on every read is still said in the refusal's words, as a 403 is: 'Not available' in the pill and nothing to try again", async () => {
  serve({ "/tasks": status(404), "/vet-records": status(404), "/farrier-history": status(404), "/injuries": status(404), "/horses": status(404) });
  await mount();
  expect(screen.getByTestId("health-refused-visits")).toHaveTextContent(/^These visits aren't available to you\.$/);
  expect(screen.getByTestId("health-refused-vet-records")).toHaveTextContent(/^These vet records aren't available to you\.$/);
  expect(screen.getByTestId("health-refused-farrier-visits")).toHaveTextContent(/^These farrier visits aren't available to you\.$/);
  expect(screen.getByTestId("health-refused-injuries")).toHaveTextContent(/^These injuries aren't available to you\.$/);
  expect(screen.getByTestId("health-refused-horses")).toHaveTextContent("Horse names aren't available to you");
  const pill = screen.getByTestId("upcoming-visits-card").querySelector("[data-tone]");
  expect(pill).toHaveTextContent("Not available");
  expect(pill).toHaveAttribute("data-tone", "info");
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  expect(signedOutLines()).toHaveLength(0);
});

test("a 500 on every read is still 'could not be loaded' with Try again in each place, and 'Not loaded' in the warning pill", async () => {
  serve({ "/tasks": status(500), "/vet-records": status(500), "/farrier-history": status(500), "/injuries": status(500), "/horses": status(500) });
  await mount();
  for (const [what, words] of [["visits", "These visits"], ["vet-records", "These vet records"], ["farrier-visits", "These farrier visits"], ["injuries", "These injuries"]]) {
    expect(screen.getByTestId(`health-failed-${what}`)).toHaveTextContent(`${words} could not be loaded. Check your connection before assuming there are none.`);
  }
  expect(screen.getByTestId("health-failed-horses")).toHaveTextContent("Horse names could not be loaded");
  const pill = screen.getByTestId("upcoming-visits-card").querySelector("[data-tone]");
  expect(pill).toHaveTextContent("Not loaded");
  expect(pill).toHaveAttribute("data-tone", "warning");
  expect(screen.getAllByRole("button", { name: "Try again" })).toHaveLength(5);
  expect(signedOutLines()).toHaveLength(0);
});
