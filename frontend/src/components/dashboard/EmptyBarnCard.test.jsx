// Dashboard Stead appears only in a valid successful empty state
// (FD-2026-09-20-29 clarification 2).
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import EmptyBarnCard from "./EmptyBarnCard";

const empty = { total_horses: 0, meds_missed: 0, active_injuries: 0, overdue_invoices: 0 };
const mount = (props) => render(<MemoryRouter><EmptyBarnCard {...props} /></MemoryRouter>);

beforeEach(() => {
  process.env.REACT_APP_ENABLE_STEAD = "true";
  window.sessionStorage.clear();
  window.matchMedia = jest.fn().mockImplementation((q) => ({ matches: false, media: q }));
  Object.defineProperty(window.navigator, "onLine", { value: true, configurable: true });
});
afterEach(() => { delete process.env.REACT_APP_ENABLE_STEAD; });

test("a loaded barn with no horses and nothing pending shows the card with Stead", () => {
  mount({ summary: empty });
  expect(screen.getByTestId("dashboard-empty-state")).toBeInTheDocument();
  expect(screen.getByTestId("stead-badge")).toHaveAttribute("data-stead-surface", "dashboard_empty_state");
  expect(screen.getByTestId("empty-barn-add-horse")).toHaveTextContent("Add a horse");
});

test("no card at all while the summary is missing or the barn has horses", () => {
  expect(mount({ summary: null }).container.innerHTML).toBe("");
  expect(mount({ summary: { ...empty, total_horses: 3 } }).container.innerHTML).toBe("");
});

test("the card stays but Stead does not render on a failed load, a refresh, offline, or with attention pending", () => {
  for (const props of [
    { summary: empty, summaryFailed: true },
    { summary: empty, refreshing: true },
    { summary: { ...empty, meds_missed: 1 } },
    { summary: { ...empty, active_injuries: 1 } },
    { summary: { ...empty, overdue_invoices: 2 } },
    { summary: { ...empty, alerts: [{ id: "a" }] } },
  ]) {
    const { unmount } = mount(props);
    expect(screen.getByTestId("dashboard-empty-state")).toBeInTheDocument();
    expect(screen.queryByTestId("stead-badge")).toBeNull();
    unmount();
  }
  Object.defineProperty(window.navigator, "onLine", { value: false, configurable: true });
  mount({ summary: empty });
  expect(screen.queryByTestId("stead-badge")).toBeNull();
});
