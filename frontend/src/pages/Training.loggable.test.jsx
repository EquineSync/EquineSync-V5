// Founder 19d (PR 4): with TRAINING_FEATURES=session_logging_restricted on, the Log session form lists only the horses
// the trainer may log on the form's date (GET /training/loggable-horses), says why, and follows a date change. With
// the switch off (or for management) the server answers restricted: false and every horse stays listed.
import React from "react";
import { render, screen, waitFor, act } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn() },
  fmtDate: (s) => `[${s}]`,
  track: jest.fn(),
}));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "trainer", barn_id: "barn", role: "trainer" } }) }));
jest.mock("../components/TrainingLogDraft", () => () => null);

// A stand-in sheet: renders renderTop for a form whose date the test sets, and keeps the fields it was given.
let sheetProps = null;
jest.mock("../components/QuickAddSheet", () => {
  const ReactInner = require("react");
  return function QuickAddSheetStandIn(props) {
    sheetProps = props;
    const [form, setForm] = ReactInner.useState({ date: props.initialValues?.date, horse_id: "" });
    if (!props.open) return null;
    return (
      <div data-testid="sheet">
        <button type="button" data-testid="sheet-next-day" onClick={() => setForm((f) => ({ ...f, date: "2099-01-02" }))}>next day</button>
        <button type="button" data-testid="sheet-pick-h1" onClick={() => setForm((f) => ({ ...f, horse_id: "h1" }))}>pick h1</button>
        <button type="button" data-testid="sheet-restore" onClick={() => setForm({ date: "2099-01-02", horse_id: "h2" })}>restore</button>
        <output data-testid="sheet-horse">{form.horse_id}</output>
        {props.renderTop(form, { fill: (values) => setForm((f) => ({ ...f, ...values })) })}
      </div>
    );
  };
});

import { api } from "../lib/api";
import Training from "./Training";

const HORSES = [{ id: "h1", name: "Valencia" }, { id: "h2", name: "Berry" }];

function mockLoads(loggable) {
  api.get.mockImplementation((url, config) => {
    if (url === "/training") return Promise.resolve({ data: [] });
    if (url === "/horses") return Promise.resolve({ data: HORSES });
    if (url === "/staff-portal/staff-directory") return Promise.resolve({ data: [] });
    if (url === "/training/loggable-horses") return Promise.resolve({ data: loggable(config?.params?.date) });
    return Promise.resolve({ data: [] });
  });
}

const horseOptions = () => sheetProps.fields.find((f) => f.key === "horse_id").opts;

async function openSheet() {
  render(<MemoryRouter><Training /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("training-add-btn"));
  await screen.findByTestId("sheet");
}

beforeEach(() => { sheetProps = null; jest.clearAllMocks(); });

test("a restricted trainer sees only the horses they may log that day, and why", async () => {
  mockLoads((date) => ({ restricted: true, date, horse_ids: ["h1"] }));
  await openSheet();
  await waitFor(() => expect(horseOptions()).toEqual([{ v: "h1", l: "Valencia" }]));
  expect(screen.getByTestId("training-add-loggable-note")).toHaveTextContent(
    "Only the horses you train here on [" );
  expect(screen.getByTestId("training-add-loggable-note")).toHaveTextContent(
    "If one is missing, ask its lead trainer or barn management to add you.");
  const call = api.get.mock.calls.find(([url]) => url === "/training/loggable-horses");
  expect(call[1]).toEqual(expect.objectContaining({ params: { date: expect.any(String) }, _expectedUser: "trainer", _expectedBarn: "barn" }));
});

test("the list follows the form's date", async () => {
  mockLoads((date) => ({ restricted: true, date, horse_ids: date === "2099-01-02" ? ["h2"] : ["h1"] }));
  await openSheet();
  await waitFor(() => expect(horseOptions()).toEqual([{ v: "h1", l: "Valencia" }]));
  await userEvent.click(screen.getByTestId("sheet-next-day"));
  await waitFor(() => expect(horseOptions()).toEqual([{ v: "h2", l: "Berry" }]));
  expect(screen.getByTestId("training-add-loggable-note")).toHaveTextContent("[2099-01-02]");
});

test("a day with no horse the trainer may log offers nothing to choose, and says so", async () => {
  mockLoads((date) => ({ restricted: true, date, horse_ids: [] }));
  await openSheet();
  await waitFor(() => expect(horseOptions()).toEqual([]));   // a required Horse with no option holds the save
  expect(screen.getByTestId("training-add-loggable-note")).toHaveTextContent(
    "You have no horses you can log on [");
});

test("a horse chosen for a day it isn't loggable on any more is cleared", async () => {
  mockLoads((date) => ({ restricted: true, date, horse_ids: date === "2099-01-02" ? ["h2"] : ["h1"] }));
  await openSheet();
  await waitFor(() => expect(horseOptions()).toEqual([{ v: "h1", l: "Valencia" }]));
  await userEvent.click(screen.getByTestId("sheet-pick-h1"));
  expect(screen.getByTestId("sheet-horse")).toHaveTextContent("h1");
  await userEvent.click(screen.getByTestId("sheet-next-day"));
  await waitFor(() => expect(horseOptions()).toEqual([{ v: "h2", l: "Berry" }]));
  await waitFor(() => expect(screen.getByTestId("sheet-horse")).toBeEmptyDOMElement());
});

test("a restored draft for another day keeps its horse while that day's list loads", async () => {
  // The draft's day (16th) allows h2; today's list (h1 only) is already in hand when the draft comes back.
  let release;
  const later = new Promise((resolve) => { release = resolve; });
  api.get.mockImplementation((url, config) => {
    if (url === "/horses") return Promise.resolve({ data: HORSES });
    if (url === "/training/loggable-horses") {
      const date = config?.params?.date;
      return date === "2099-01-02" ? later.then(() => ({ data: { restricted: true, date, horse_ids: ["h2"] } }))
        : Promise.resolve({ data: { restricted: true, date, horse_ids: ["h1"] } });
    }
    return Promise.resolve({ data: [] });
  });
  await openSheet();
  await waitFor(() => expect(horseOptions()).toEqual([{ v: "h1", l: "Valencia" }]));
  await userEvent.click(screen.getByTestId("sheet-restore"));
  await act(async () => {});
  expect(screen.getByTestId("sheet-horse")).toHaveTextContent("h2");   // not cleared on today's list
  await act(async () => { release(); });
  await waitFor(() => expect(horseOptions()).toEqual([{ v: "h2", l: "Berry" }]));
  expect(screen.getByTestId("sheet-horse")).toHaveTextContent("h2");
});

test("unrestricted (switch off, or management): every horse, no note", async () => {
  mockLoads((date) => ({ restricted: false, date, horse_ids: null }));
  await openSheet();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/training/loggable-horses", expect.anything()));
  await act(async () => {});   // let the answer land before reading what it left
  expect(horseOptions()).toEqual([{ v: "h1", l: "Valencia" }, { v: "h2", l: "Berry" }]);
  expect(screen.queryByTestId("training-add-loggable-note")).not.toBeInTheDocument();
});

test("a list that can't be read leaves every horse listed (the save still refuses)", async () => {
  api.get.mockImplementation((url) => {
    if (url === "/horses") return Promise.resolve({ data: HORSES });
    if (url === "/training/loggable-horses") return Promise.reject(new Error("503"));
    return Promise.resolve({ data: [] });
  });
  await openSheet();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/training/loggable-horses", expect.anything()));
  await act(async () => {});
  expect(horseOptions()).toEqual([{ v: "h1", l: "Valencia" }, { v: "h2", l: "Berry" }]);
  expect(screen.queryByTestId("training-add-loggable-note")).not.toBeInTheDocument();
});
