// Onboarding completion Stead: only once setup is complete and nothing is
// loading, failed, or blocking (FD-2026-09-20-29).
import React from "react";
import { render, screen } from "@testing-library/react";

import SetupCompletePanel from "./SetupCompletePanel";
jest.mock("../../hooks/useWriteQueueStatus", () => () => mockWrites());
let mockWriteState = { unsent: 0, failed: 0, held: 0 };
const mockWrites = () => mockWriteState;

beforeEach(() => {
  mockWriteState = { unsent: 0, failed: 0, held: 0 };
  process.env.REACT_APP_ENABLE_STEAD = "true";
  window.sessionStorage.clear();
  window.matchMedia = jest.fn().mockImplementation((q) => ({ matches: false, media: q }));
});
afterEach(() => { delete process.env.REACT_APP_ENABLE_STEAD; });

test("shows the panel with Stead once setup is complete", () => {
  render(<SetupCompletePanel progress={{ completed: true }} />);
  expect(screen.getByTestId("onboarding-complete-panel")).toHaveTextContent("Setup complete");
  expect(screen.getByTestId("stead-badge")).toHaveAttribute("data-stead-surface", "onboarding_completion");
});

test("no panel before completion; panel without Stead when loading failed or blockers remain", () => {
  expect(render(<SetupCompletePanel progress={{ completed: false }} />).container.innerHTML).toBe("");
  expect(render(<SetupCompletePanel progress={null} />).container.innerHTML).toBe("");
  for (const props of [{ progress: { completed: true }, loadError: true }, { progress: { completed: true }, blockers: [{ step_id: "barn" }] }]) {
    const { unmount } = render(<SetupCompletePanel {...props} />);
    expect(screen.getByTestId("onboarding-complete-panel")).toBeInTheDocument();
    expect(screen.queryByTestId("stead-badge")).toBeNull();
    unmount();
  }
});

// FF-47-R007: the flag removes only the badge; setup completion still shows.
test("with the flag off the completion panel is unchanged except that Stead is absent", () => {
  const on = render(<SetupCompletePanel progress={{ completed: true }} />);
  on.getByTestId("stead-badge").remove();
  const withoutBadge = on.container.innerHTML;
  on.unmount();
  for (const value of ["false", "", undefined]) {
    if (value === undefined) delete process.env.REACT_APP_ENABLE_STEAD;
    else process.env.REACT_APP_ENABLE_STEAD = value;
    const off = render(<SetupCompletePanel progress={{ completed: true }} />);
    expect(off.queryByTestId("stead-badge")).toBeNull();
    expect(off.getByTestId("onboarding-complete-panel")).toHaveTextContent("Setup complete");
    expect(off.container.innerHTML).toBe(withoutBadge);
    off.unmount();
  }
});

// FF-47-R001/R005: unknown blockers and unsettled offline writes refuse Stead.
test.each([
  ["blockers that are not a list", { blockers: null }, {}],
  ["an unsent write", {}, { unsent: 1 }],
  ["a failed write", {}, { failed: 2 }],
  ["a write held for review", {}, { held: 1 }],
])("the completion panel shows without Stead when there are %s", (_name, props, writes) => {
  mockWriteState = { unsent: 0, failed: 0, held: 0, ...writes };
  render(<SetupCompletePanel progress={{ completed: true }} {...props} />);
  expect(screen.getByTestId("onboarding-complete-panel")).toBeInTheDocument();
  expect(screen.queryByTestId("stead-badge")).toBeNull();
});
