import React from "react";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import EmptyBarnCard from "./EmptyBarnCard";
jest.mock("../../hooks/useWriteQueueStatus", () => () => mockWrites());
let mockWriteState = { unsent: 0, failed: 0, held: 0 };
const mockWrites = () => mockWriteState;

const empty = { total_horses: 0, meds_missed: 0, active_injuries: 0, overdue_invoices: 0 };
const mount = props => render(<MemoryRouter><EmptyBarnCard {...props} /></MemoryRouter>);
const originalMotion = window.matchMedia;
const originalOnline = Object.getOwnPropertyDescriptor(window.navigator, "onLine");
const originalFlag = process.env.REACT_APP_ENABLE_STEAD;

beforeEach(() => {
  mockWriteState = { unsent: 0, failed: 0, held: 0 };
  process.env.REACT_APP_ENABLE_STEAD = "true";
  window.sessionStorage.clear();
  window.matchMedia = jest.fn().mockImplementation(query => ({ matches: false, media: query }));
  Object.defineProperty(window.navigator, "onLine", { value: true, configurable: true });
});
afterEach(() => {
  cleanup();
  window.sessionStorage.clear();
  window.matchMedia = originalMotion;
  if (originalOnline) Object.defineProperty(window.navigator, "onLine", originalOnline);
  else delete window.navigator.onLine;
  if (originalFlag === undefined) delete process.env.REACT_APP_ENABLE_STEAD;
  else process.env.REACT_APP_ENABLE_STEAD = originalFlag;
});

test("C1-U01 confirmed numeric zero preserves first-horse guidance and existing destination", () => {
  mount({ summary: empty });
  expect(screen.getByTestId("dashboard-empty-state")).toHaveTextContent("Your barn is ready for its first horse.");
  expect(screen.getByRole("link", { name: "Add a horse" })).toHaveAttribute("href", "/horses");
  expect(screen.getByTestId("stead-badge")).toHaveAttribute("data-stead-surface", "dashboard_empty_state");
  expect(screen.getByTestId("stead-badge")).toHaveAttribute("data-stead-reveal", "once");
});

test.each([
  ["missing", undefined], ["null", null], ["false", false], ["true", true],
  ["empty string", ""], ["whitespace", " "], ["numeric string", "0"],
  ["empty array", []], ["array", [0]], ["object", {}],
  ["NaN", NaN], ["infinity", Infinity], ["negative infinity", -Infinity],
  ["negative", -1], ["positive", 3], ["fraction", 0.5],
])("C1-U02 %s count cannot claim a confirmed empty barn", (_name, count) => {
  mount({ summary: { ...empty, total_horses: count } });
  expect(screen.queryByTestId("dashboard-empty-state")).not.toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "Add a horse" })).not.toBeInTheDocument();
  expect(screen.queryByTestId("stead-badge")).not.toBeInTheDocument();
});

test.each([undefined, null, {}])("C1-U03 absent summary/count %p is not an empty barn", summary => {
  mount({ summary });
  expect(screen.queryByTestId("dashboard-empty-state")).not.toBeInTheDocument();
});

test("C1-U04 rerender changes guidance only with a confirmed count", () => {
  const view = mount({ summary: {} });
  expect(screen.queryByTestId("dashboard-empty-state")).not.toBeInTheDocument();
  view.rerender(<MemoryRouter><EmptyBarnCard summary={empty} /></MemoryRouter>);
  expect(screen.getByTestId("dashboard-empty-state")).toBeInTheDocument();
  view.rerender(<MemoryRouter><EmptyBarnCard summary={{ ...empty, total_horses: 1 }} /></MemoryRouter>);
  expect(screen.queryByTestId("dashboard-empty-state")).not.toBeInTheDocument();
  view.rerender(<MemoryRouter><EmptyBarnCard summary={empty} /></MemoryRouter>);
  expect(screen.getByTestId("dashboard-empty-state")).toBeInTheDocument();
  view.rerender(<MemoryRouter><EmptyBarnCard summary={{}} /></MemoryRouter>);
  expect(screen.queryByTestId("dashboard-empty-state")).not.toBeInTheDocument();
});

test.each([
  ["failed", { summaryFailed: true }], ["refreshing", { refreshing: true }],
  ["missed medications", { summary: { ...empty, meds_missed: 1 } }],
  ["injury", { summary: { ...empty, active_injuries: 1 } }],
  ["overdue invoice", { summary: { ...empty, overdue_invoices: 1 } }],
  ["alert", { summary: { ...empty, alerts: [{ id: "synthetic" }] } }],
])("C1-U05 confirmed-zero %s preserves the plain card and suppresses Stead", (_name, props) => {
  mount({ summary: empty, ...props });
  expect(screen.getByTestId("dashboard-empty-state")).toBeInTheDocument();
  expect(screen.queryByTestId("stead-badge")).not.toBeInTheDocument();
});

test("C1-U05 offline confirmed zero preserves the existing plain-card behavior", () => {
  Object.defineProperty(window.navigator, "onLine", { value: false, configurable: true });
  mount({ summary: empty });
  expect(screen.getByTestId("dashboard-empty-state")).toBeInTheDocument();
  expect(screen.queryByTestId("stead-badge")).not.toBeInTheDocument();
});

test("C1-U06 flag-off preserves the card without Stead", () => {
  process.env.REACT_APP_ENABLE_STEAD = "false";
  mount({ summary: empty });
  expect(screen.getByTestId("dashboard-empty-state")).toBeInTheDocument();
  expect(screen.queryByTestId("stead-badge")).not.toBeInTheDocument();
});

test("C1-U06 reduced motion preserves decorative Stead without reveal motion", () => {
  window.matchMedia = jest.fn().mockImplementation(query => ({ matches: query === "(prefers-reduced-motion: reduce)", media: query }));
  mount({ summary: empty });
  expect(screen.getByTestId("stead-badge")).toHaveAttribute("aria-hidden", "true");
  expect(screen.getByTestId("stead-badge")).toHaveAttribute("data-stead-reveal", "still");
  expect(screen.getByTestId("stead-badge")).not.toHaveClass("stead-badge--reveal");
});

// FF-47-R005: serious, unknown and unsettled contexts keep the plain card and refuse Stead.
test.each([
  ["an open incident", { summary: { ...empty, open_incidents: 1 } }],
  ["a billing review hold", { summary: { ...empty, billing_summary: { review_required_count: 2 } } }],
  ["unknown invoice aging", { summary: { ...empty, billing_summary: { aging_review_count: 1 } } }],
  ["unknown overdue count", { summary: { ...empty, overdue_invoices: null } }],
  ["a non-numeric attention count", { summary: { ...empty, meds_missed: "0" } }],
])("C1-U07 confirmed-zero with %s suppresses Stead", (_name, props) => {
  mount(props);
  expect(screen.getByTestId("dashboard-empty-state")).toBeInTheDocument();
  expect(screen.queryByTestId("stead-badge")).not.toBeInTheDocument();
});

test.each([["unsent", { unsent: 1 }], ["failed", { failed: 1 }], ["held for review", { held: 1 }]])(
  "C1-U08 an offline write that is %s suppresses Stead", (_name, writes) => {
    mockWriteState = { unsent: 0, failed: 0, held: 0, ...writes };
    mount({ summary: empty });
    expect(screen.getByTestId("dashboard-empty-state")).toBeInTheDocument();
    expect(screen.queryByTestId("stead-badge")).not.toBeInTheDocument();
  });

test("C1-U08 an absent billing summary and absent counts still allow Stead on a confirmed empty barn", () => {
  mount({ summary: { total_horses: 0 } });
  expect(screen.getByTestId("stead-badge")).toBeInTheDocument();
});
