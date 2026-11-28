// FF-01-R006 (R006-1c-2), the lead (24 Nov 2026): "A 401 means the same thing on every screen: clear what was shown and
// say "Sign in again to see this." A 403 or 404 and a plain failure stay exactly as each screen has them today."
// The read is the active prescriptions (GET /task-templates?category=medication&active=true). A 403 and no response are
// in Medications.loadStates.test.jsx ("a refusal of the prescriptions is said in neutral words, with nothing to try
// again", "a failed read of the prescriptions says so, and Try again reads them again").
import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import Medications from "./Medications";
import { api } from "../lib/api";
import { resetDoseOutcomeRules } from "../lib/doseOutcomes";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
jest.mock("../components/InstructionReviewNotice", () => ({ InstructionReviewNotices: () => null }));
jest.mock("../lib/engineTasks", () => ({
  horseLabel: () => "Comet",
  useEngineTasksToday: () => ({ tasks: [], horses: {}, loading: false, complete: jest.fn(), skip: jest.fn(),
    syncStateForTask: () => undefined, instructionReviews: {}, earlierError: false, readError: false }),
}));

const TEMPLATES = "/task-templates?category=medication&active=true";
// A request held open until the test ends it.
const held = () => {
  const request = {};
  request.promise = new Promise((resolve, reject) => { request.answer = resolve; request.fail = reject; });
  return request;
};
let templates;   // the prescriptions read's answers, in order; the last one repeats
beforeEach(() => {
  resetDoseOutcomeRules(); window.localStorage.clear(); templates = [];
  api.get.mockImplementation((path) => {
    if (path !== TEMPLATES) return Promise.reject({ response: { status: 404 } });
    const next = templates.length > 1 ? templates.shift() : templates[0];
    return next();
  });
});
const prescriptions = () => screen.getByTestId("med-prescriptions-card");
const templateReads = () => api.get.mock.calls.filter(([path]) => path === TEMPLATES).length;

test("a 401 on the prescriptions read clears what the card showed and says to sign in again, with nothing to try again", async () => {
  const retry = held();
  templates = [() => Promise.reject({ response: { status: 500 } }), () => retry.promise];
  await act(async () => { render(<Medications />); });
  // The failed read's line and its button are there; Try again starts the read that is held open.
  expect(screen.getByTestId("med-prescriptions-failed")).toHaveTextContent("Active prescriptions could not be loaded");
  await act(async () => { fireEvent.click(within(prescriptions()).getByRole("button", { name: "Try again" })); });
  // Just before the 401: the card says it is loading.
  expect(within(prescriptions()).getByRole("status")).toHaveTextContent("Loading…");
  expect(screen.queryByTestId("med-prescriptions-read-signed-out")).toBeNull();
  expect(templateReads()).toBe(2);

  await act(async () => { retry.fail({ response: { status: 401 } }); });

  expect(screen.getByTestId("med-prescriptions-read-signed-out")).toHaveTextContent(/^Sign in again to see this\.$/);
  expect(prescriptions()).not.toHaveTextContent("Loading…");
  expect(screen.queryByTestId("med-prescriptions-failed")).toBeNull();
  expect(screen.queryByTestId("med-prescriptions-refused")).toBeNull();
  expect(prescriptions()).not.toHaveTextContent("could not be loaded");
  expect(screen.queryByText("No active medication templates.")).toBeNull();
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  expect(within(prescriptions()).queryByRole("alert")).toBeNull();
  // The card's own heading stays, the other card is as it was, and no further read is started.
  expect(within(prescriptions()).getByRole("heading", { name: "Active prescriptions" })).toBeInTheDocument();
  expect(screen.getByTestId("med-today-card")).toHaveTextContent("No doses scheduled today.");
  expect(templateReads()).toBe(2);
});

// Unchanged.
test("a 404 on the prescriptions read is still said in the refusal's words, as a 403 is", async () => {
  templates = [() => Promise.reject({ response: { status: 404 } })];
  await act(async () => { render(<Medications />); });
  expect(screen.getByTestId("med-prescriptions-refused")).toHaveTextContent(/^Active prescriptions aren't available to you\.$/);
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  expect(screen.queryByTestId("med-prescriptions-read-signed-out")).toBeNull();
});

test("a 500 on the prescriptions read is still 'could not be loaded' with Try again, never the sign-in line", async () => {
  templates = [() => Promise.reject({ response: { status: 500 } })];
  await act(async () => { render(<Medications />); });
  expect(screen.getByTestId("med-prescriptions-failed")).toHaveTextContent(
    "Active prescriptions could not be loaded. Check your connection before assuming there are none.");
  expect(within(prescriptions()).getByRole("button", { name: "Try again" })).toBeEnabled();
  expect(screen.queryByText("No active medication templates.")).toBeNull();
  expect(screen.queryByTestId("med-prescriptions-read-signed-out")).toBeNull();
});
