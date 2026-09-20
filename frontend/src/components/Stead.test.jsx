// Stead is decorative: hidden from assistive technology, no focus, no click,
// no accessible name; one reveal per session; none under reduced motion.
import React from "react";
import { render, screen } from "@testing-library/react";

import Stead, { STEAD_REVEAL_KEY } from "./stead/Stead";

const allowed = { surface: "dashboard_empty_state", route: "/", state: { loaded: true } };
let reduced = false;

beforeEach(() => {
  process.env.REACT_APP_ENABLE_STEAD = "true";
  window.sessionStorage.clear();
  window.matchMedia = jest.fn().mockImplementation((q) => ({ matches: reduced && q.includes("reduced-motion"), media: q }));
  reduced = false;
});
afterEach(() => { delete process.env.REACT_APP_ENABLE_STEAD; });

test("renders decorative only: aria-hidden, unfocusable, no role, no handler, no text", () => {
  const { container } = render(<Stead {...allowed} />);
  const badge = screen.getByTestId("stead-badge");
  expect(badge).toHaveAttribute("aria-hidden", "true");
  expect(badge).not.toHaveAttribute("tabindex");
  expect(badge).not.toHaveAttribute("role");
  expect(badge).not.toHaveAttribute("aria-label");
  expect(badge.textContent).toBe("");
  expect(badge.onclick).toBeNull();
  expect(container.querySelectorAll("button, a, input, [tabindex]").length).toBe(0);
  const img = container.querySelector("img");
  expect(img).toHaveAttribute("alt", "");            // no accessible name
  expect(img).toHaveAttribute("aria-hidden", "true");
  expect(img).toHaveAttribute("draggable", "false");
});

test("reveals once per session, then stays still; nothing durable is written", () => {
  const first = render(<Stead {...allowed} />);
  expect(screen.getByTestId("stead-badge")).toHaveAttribute("data-stead-reveal", "once");
  expect(window.sessionStorage.getItem(STEAD_REVEAL_KEY)).toBe("1");
  expect(window.localStorage.getItem(STEAD_REVEAL_KEY)).toBeNull();
  first.unmount();
  render(<Stead {...allowed} />);
  expect(screen.getByTestId("stead-badge")).toHaveAttribute("data-stead-reveal", "still");
});

test("under prefers-reduced-motion the badge is still from the first render", () => {
  reduced = true;
  render(<Stead {...allowed} />);
  const badge = screen.getByTestId("stead-badge");
  expect(badge).toHaveAttribute("data-stead-reveal", "still");
  expect(badge.className).not.toContain("stead-badge--reveal");
});

test("does not mount when the flag is off, the surface is not approved, or the state is not a clean success", () => {
  process.env.REACT_APP_ENABLE_STEAD = "false";
  expect(render(<Stead {...allowed} />).container.innerHTML).toBe("");
  process.env.REACT_APP_ENABLE_STEAD = "true";
  expect(render(<Stead {...allowed} surface="help_moment" />).container.innerHTML).toBe("");
  expect(render(<Stead {...allowed} route="/medications" />).container.innerHTML).toBe("");
  for (const bad of [{ loaded: true, error: true }, { loaded: true, loading: true }, { loaded: true, offline: true },
                     { loaded: true, warning: 2 }, { loaded: true, permissionDenied: true }, { loaded: false }]) {
    expect(render(<Stead {...allowed} state={bad} />).container.innerHTML).toBe("");
  }
});
