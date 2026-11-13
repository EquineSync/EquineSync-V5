// FF-10-R009: the Medications screen's active prescriptions say when their read failed; never "No active medication
// templates." for a read that didn't answer.
import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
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
let templatesDown;
beforeEach(() => {
  resetDoseOutcomeRules(); window.localStorage.clear(); templatesDown = true;
  api.get.mockImplementation((path) => (path === TEMPLATES
    ? (templatesDown ? Promise.reject(new Error("Network Error"))
      : Promise.resolve({ data: { items: [{ id: "t1", title: "Bute", linked_horse_ids: [], payload_defaults: { med_name: "Bute" } }] } }))
    : Promise.reject({ response: { status: 404 } })));
});

test("a failed read of the prescriptions says so, and Try again reads them again", async () => {
  await act(async () => { render(<Medications />); });
  expect(screen.getByTestId("med-prescriptions-failed")).toHaveTextContent("Active prescriptions could not be loaded");
  expect(screen.queryByText("No active medication templates.")).toBeNull();
  templatesDown = false;
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Try again" })); });
  expect(screen.queryByTestId("med-prescriptions-failed")).toBeNull();
  expect(screen.getByText(/All horses · Bute/)).toBeInTheDocument();
});

test("an empty read still says there are none", async () => {
  api.get.mockImplementation((path) => (path === TEMPLATES ? Promise.resolve({ data: { items: [] } })
    : Promise.reject({ response: { status: 404 } })));
  await act(async () => { render(<Medications />); });
  expect(screen.getByText("No active medication templates.")).toBeInTheDocument();
});

test("a refusal of the prescriptions is said in neutral words, with nothing to try again", async () => {
  api.get.mockImplementation((path) => (path === TEMPLATES ? Promise.reject({ response: { status: 403 } })
    : Promise.reject({ response: { status: 404 } })));
  await act(async () => { render(<Medications />); });
  expect(screen.getByTestId("med-prescriptions-refused")).toHaveTextContent(/^Active prescriptions aren't available to you\.$/);
  expect(screen.queryByText("No active medication templates.")).toBeNull();
  expect(screen.queryByText(/connection/)).toBeNull();
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
});
