// FF-02-R006 (IDENTITY_FEATURES=onboarding_gates), clause 2: when the server names the step to resume, the setup card
// shows no percentage, Resume opens that step, and each step opens itself. Without it the card is as before.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import SetupConciergeCard from "./SetupConciergeCard";

const STEPS = [{ id: "barn", label: "Barn Profile" }, { id: "locations", label: "Locations" }, { id: "owners", label: "Owners" }];
const show = (progress) => render(<MemoryRouter><SetupConciergeCard progress={progress} steps={STEPS} /></MemoryRouter>);
const href = (testId) => screen.getByTestId(testId).getAttribute("href");

test("without a step to resume, the card is as before", () => {
  show({ percent: 33, steps: { barn: "complete" } });
  expect(screen.getByTestId("setup-checklist-card")).toHaveTextContent("33% complete");
  expect(href("resume-setup")).toBe("/setup/facility");
  expect(href("checklist-owners")).toBe("/setup/facility");
});

test("with a step to resume, Resume opens it and the card shows no percentage", () => {
  show({ percent: 33, steps: { barn: "complete", locations: "skipped" }, resume_step: "owners" });
  expect(screen.getByTestId("setup-checklist-card")).not.toHaveTextContent("% complete");
  expect(screen.queryByTestId("setup-progress-bar")).not.toBeInTheDocument();
  expect(href("resume-setup")).toBe("/setup/facility?step=owners");
});

test("with the switch on, each step opens itself", () => {
  show({ percent: 33, steps: { barn: "complete" }, resume_step: "locations" });
  expect(href("checklist-barn")).toBe("/setup/facility?step=barn");
  expect(href("checklist-owners")).toBe("/setup/facility?step=owners");
});

test("with nothing left to resume, Resume opens the setup where it left off", () => {
  show({ percent: 90, steps: { barn: "complete", locations: "complete", owners: "complete" }, resume_step: null });
  expect(href("resume-setup")).toBe("/setup/facility");
  expect(screen.getByTestId("setup-checklist-card")).not.toHaveTextContent("% complete");
});
