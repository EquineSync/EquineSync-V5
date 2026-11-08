// The Stead launch wave (founder answer, 8 Nov 2026: "Yes, once a day"):
// both switches, the native shell and the start path, at most once a day,
// the still pose under reduced motion, a tap ends it, decorative only.
import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";

import SteadLaunchWave, {
  FADE_MS, FRAME_MS, LAUNCH_WAVE_DAY_KEY, STILL_MS, WAVE_SEQUENCE, decideLaunchWave, localDay,
} from "./stead/SteadLaunchWave";

const ON = { REACT_APP_ENABLE_STEAD: "true", REACT_APP_ENABLE_STEAD_LAUNCH_WAVE: "true" };
let reduced = false;

function setShell(native) {
  window.Capacitor = native ? { isNativePlatform: () => true, getPlatform: () => "ios" } : undefined;
}

function setPath(path) {
  window.history.replaceState({}, "", path);
}

beforeEach(() => {
  jest.useFakeTimers();
  window.localStorage.clear();
  reduced = false;
  window.matchMedia = jest.fn().mockImplementation((q) => ({ matches: reduced && q.includes("reduced-motion"), media: q }));
  setShell(true);
  setPath("/");
});

afterEach(() => {
  jest.useRealTimers();
  delete window.Capacitor;
  setPath("/");
});

test("plays rest, lift, reach, lift, reach, rest, then fades and is gone", () => {
  render(<SteadLaunchWave env={ON} />);
  const seen = [];
  for (let i = 0; i < WAVE_SEQUENCE.length; i += 1) {
    seen.push(screen.getByTestId("stead-launch-wave").getAttribute("data-stead-pose"));
    act(() => { jest.advanceTimersByTime(FRAME_MS); });
  }
  expect(seen).toEqual(["rest", "lift", "reach", "lift", "reach", "rest"]);
  expect(screen.getByTestId("stead-launch-wave")).toHaveClass("stead-launch-wave--leaving");
  act(() => { jest.advanceTimersByTime(FADE_MS); });
  expect(screen.queryByTestId("stead-launch-wave")).toBeNull();
});

test("is decorative only: hidden from assistive technology, nothing focusable, no text", () => {
  const { container } = render(<SteadLaunchWave env={ON} />);
  const wave = screen.getByTestId("stead-launch-wave");
  expect(wave).toHaveAttribute("aria-hidden", "true");
  expect(wave).not.toHaveAttribute("role");
  expect(wave).not.toHaveAttribute("tabindex");
  expect(wave.textContent).toBe("");
  expect(container.querySelectorAll("button, a, input, [tabindex]").length).toBe(0);
  const imgs = container.querySelectorAll("img");
  expect(imgs.length).toBe(3);
  imgs.forEach((img) => {
    expect(img).toHaveAttribute("alt", "");
    expect(img).toHaveAttribute("aria-hidden", "true");
  });
  expect(container.querySelectorAll(".stead-launch-wave__pose--on").length).toBe(1);
});

test("plays at most once a day on a device, and stores only the date", () => {
  const first = render(<SteadLaunchWave env={ON} />);
  expect(screen.getByTestId("stead-launch-wave")).toBeInTheDocument();
  expect(window.localStorage.getItem(LAUNCH_WAVE_DAY_KEY)).toBe(localDay());
  expect(Object.keys(window.localStorage)).toEqual([LAUNCH_WAVE_DAY_KEY]);
  first.unmount();
  render(<SteadLaunchWave env={ON} />);
  expect(screen.queryByTestId("stead-launch-wave")).toBeNull();
});

test("a stored earlier day plays again", () => {
  window.localStorage.setItem(LAUNCH_WAVE_DAY_KEY, "2026-11-07");
  expect(decideLaunchWave({ env: ON, native: true, initialPath: "/", now: new Date(2026, 10, 8, 9) })).toBe("wave");
  window.localStorage.setItem(LAUNCH_WAVE_DAY_KEY, "2026-11-08");
  expect(decideLaunchWave({ env: ON, native: true, initialPath: "/", now: new Date(2026, 10, 8, 23) })).toBeNull();
});

test("reduced motion shows the still rest pose briefly, with no frames and no fade", () => {
  reduced = true;
  render(<SteadLaunchWave env={ON} />);
  const wave = screen.getByTestId("stead-launch-wave");
  expect(wave).toHaveAttribute("data-stead-launch", "still");
  expect(wave).toHaveAttribute("data-stead-pose", "rest");
  act(() => { jest.advanceTimersByTime(STILL_MS - 1); });
  expect(screen.getByTestId("stead-launch-wave")).toHaveAttribute("data-stead-pose", "rest");
  expect(screen.getByTestId("stead-launch-wave")).not.toHaveClass("stead-launch-wave--leaving");
  act(() => { jest.advanceTimersByTime(1); });
  expect(screen.queryByTestId("stead-launch-wave")).toBeNull();
});

test("a tap ends it at once", () => {
  render(<SteadLaunchWave env={ON} />);
  fireEvent.click(screen.getByTestId("stead-launch-wave"));
  expect(screen.queryByTestId("stead-launch-wave")).toBeNull();
});

test.each([
  ["either switch off", { REACT_APP_ENABLE_STEAD: "true" }, true, "/"],
  ["the Stead switch off", { REACT_APP_ENABLE_STEAD_LAUNCH_WAVE: "true" }, true, "/"],
  ["a plain browser", ON, false, "/"],
  ["a first path other than the start path", ON, true, "/medications"],
  ["the sign-in page as first path", ON, true, "/login"],
])("no wave with %s", (_label, env, native, path) => {
  setShell(native);
  setPath(path);
  render(<SteadLaunchWave env={env} />);
  expect(screen.queryByTestId("stead-launch-wave")).toBeNull();
  expect(window.localStorage.getItem(LAUNCH_WAVE_DAY_KEY)).toBeNull();
});

test("storage that cannot be read means no wave", () => {
  const spy = jest.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("blocked"); });
  try {
    render(<SteadLaunchWave env={ON} />);
    expect(screen.queryByTestId("stead-launch-wave")).toBeNull();
  } finally {
    spy.mockRestore();
  }
});
