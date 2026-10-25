import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import SetupConciergeCard from "./SetupConciergeCard";

// FF-05-R011: setup is self-service. The card must not suggest a staffed
// concierge service, deliverables or first-week timing that do not exist.
test("the setup card describes self-service setup and offers support", () => {
  render(
    <MemoryRouter>
      <SetupConciergeCard progress={{ percent: 40, steps: { barn: "complete" } }} steps={[{ id: "barn", label: "Barn" }]} />
    </MemoryRouter>,
  );
  const card = screen.getByTestId("setup-checklist-card");
  expect(card).toHaveTextContent("Guided setup");
  expect(card).not.toHaveTextContent(/concierge|first week|our team will/i);
  expect(screen.getByTestId("setup-self-service-note")).toHaveTextContent("You set this up yourself");
  expect(screen.getByRole("link", { name: "contact support" })).toHaveAttribute("href", "/support");
});
