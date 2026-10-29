// Dashboard Stead appears only in a valid successful empty state
// (FD-2026-09-20-29 clarification 2).
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

jest.mock("../../lib/writeQueue", () => ({ load: jest.fn(() => []), subscribe: jest.fn(() => () => {}) }));
import { load } from "../../lib/writeQueue";
import EmptyBarnCard from "./EmptyBarnCard";

const empty = { total_horses: 0, meds_missed: 0, active_injuries: 0, overdue_invoices: 0 };
const mount = (props) => render(<MemoryRouter><EmptyBarnCard {...props} /></MemoryRouter>);

beforeEach(() => {
  load.mockReset(); load.mockReturnValue([]);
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

// FF-47-R007: the flag removes only the badge. The card, its copy and its
// action are byte-identical with the flag off.
test("with the flag off the card is unchanged except that Stead is absent", () => {
  const on = mount({ summary: empty });
  on.getByTestId("stead-badge").remove();
  const withoutBadge = on.container.innerHTML;
  on.unmount();
  for (const value of ["false", "", "1", "yes", undefined]) {
    if (value === undefined) delete process.env.REACT_APP_ENABLE_STEAD;
    else process.env.REACT_APP_ENABLE_STEAD = value;
    const off = mount({ summary: empty });
    expect(off.queryByTestId("stead-badge")).toBeNull();
    expect(off.getByTestId("empty-barn-add-horse")).toHaveTextContent("Add a horse");
    expect(off.container.innerHTML).toBe(withoutBadge);
    off.unmount();
  }
});

// FF-47-R001/R005 with the real write-queue hook: a failed or held write, or an
// unreadable queue, refuses Stead from the very first render, so the badge
// never paints and the once-per-session reveal is never spent.
test.each([
  ["a failed write", () => load.mockReturnValue([{ state: "failed" }])],
  ["a write held for review", () => load.mockReturnValue([{ state: "held" }])],
  ["an unreadable queue", () => load.mockImplementation(() => { throw new Error("Device storage is unavailable"); })],
])("with %s the badge is never rendered, even on the first commit", (_name, arrange) => {
  arrange();
  const view = mount({ summary: empty });
  expect(screen.getByTestId("dashboard-empty-state")).toBeInTheDocument();
  expect(view.container.querySelector("[data-testid='stead-badge']")).toBeNull();
  expect(window.sessionStorage.length).toBe(0);
});

test.each([["alerts that are not a list", { alerts: null }], ["a billing summary that is not an object", { billing_summary: "held" }]])(
  "%s are unknown and refuse the badge", (_name, extra) => {
    mount({ summary: { ...empty, ...extra } });
    expect(screen.getByTestId("dashboard-empty-state")).toBeInTheDocument();
    expect(screen.queryByTestId("stead-badge")).toBeNull();
  });
