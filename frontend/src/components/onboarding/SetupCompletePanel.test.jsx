// Onboarding completion Stead: only once setup is complete and nothing is
// loading, failed, or blocking (FD-2026-09-20-29).
import React from "react";
import { render, screen } from "@testing-library/react";

import SetupCompletePanel from "./SetupCompletePanel";

beforeEach(() => {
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
